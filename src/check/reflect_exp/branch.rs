use super::*;

type IfBranch = (Option<String>, ExprId, Vec<StmtId>);

impl Checker<'_> {
    pub(super) fn rf_try_diverge_expr(
        &mut self,
        arena: &mut Arena,
        id: ExprId,
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> Option<Vec<StmtId>> {
        match arena.get_expr(id).0 {
            Expr::IfExpr {
                cond_bind,
                cond,
                then_body,
                elifs,
                else_body,
            } => {
                let (first, elifs, fallback) = (
                    (cond_bind.clone(), *cond, then_body.clone()),
                    elifs.clone(),
                    else_body.clone(),
                );
                let (live, fallback) = self.rf_simplify_if(arena, first, elifs, fallback, ec, lim);
                (live.is_empty()
                    && (block_diverges(arena, &fallback)
                        || block_stops_comptime(arena, &fallback, ec)))
                .then(|| self.rf_expand_stmts(arena, &fallback, ec, lim))
            }
            Expr::MatchExpr { scrut, .. } => {
                let (cv, true) = self.rf_eval_ct(arena, *scrut, ec, lim)? else {
                    return None;
                };
                let Expr::MatchExpr { arms, .. } = arena.get_expr(id).0 else { unreachable!() };
                let picked = self.rf_prune_match(ec.mi, &cv, arms)?;
                (block_diverges(arena, &picked) || block_stops_comptime(arena, &picked, ec))
                    .then(|| self.rf_expand_stmts(arena, &picked, ec, lim))
            }
            _ => None,
        }
    }

    pub(super) fn rf_expand_bound_block(
        &mut self,
        arena: &mut Arena,
        bind: &Option<String>,
        body: &[StmtId],
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> Vec<StmtId> {
        let mark = ec.scope.len();
        if let Some(b) = bind {
            ec.scope.push(b.clone());
        }
        let res = self.rf_expand_stmts(arena, body, ec, lim);
        ec.scope.truncate(mark);
        res
    }

    pub(super) fn rf_expand_arms(
        &mut self,
        arena: &mut Arena,
        mut arms: Vec<MatchArm>,
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> Vec<MatchArm> {
        for arm in &mut arms {
            let mark = ec.scope.len();
            Self::rf_bind_pat(&arm.pat, &mut ec.scope);
            arm.body = self.rf_expand_stmts(arena, &arm.body, ec, lim);
            ec.scope.truncate(mark);
        }
        arms
    }

    fn rf_bind_pat(pat: &Pattern, scope: &mut Vec<String>) {
        match pat {
            Pattern::Variant { binds, .. } => {
                for b in binds {
                    if b != "_" {
                        scope.push(b.clone());
                    }
                }
            }
            Pattern::Or(ps) => {
                if let Some(first) = ps.first() {
                    Self::rf_bind_pat(first, scope);
                }
            }
            _ => {}
        }
    }

    pub(super) fn rf_expand_branches(
        &mut self,
        arena: &mut Arena,
        live: Vec<IfBranch>,
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> Option<(IfBranch, Vec<IfBranch>)> {
        let mut branches = live.into_iter().map(|(bind, cond, body)| {
            let cond = self.rf_expand_expr(arena, cond, ec, lim);
            let body = self.rf_expand_bound_block(arena, &bind, &body, ec, lim);
            (bind, cond, body)
        });
        Some((branches.next()?, branches.collect()))
    }

    pub(super) fn rf_simplify_if(
        &mut self,
        arena: &mut Arena,
        first: IfBranch,
        elifs: Vec<IfBranch>,
        mut fallback: Vec<StmtId>,
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> (Vec<IfBranch>, Vec<StmtId>) {
        let mut live = Vec::new();
        for (bind, c, body) in std::iter::once(first).chain(elifs) {
            if bind.is_none()
                && let Some((CtVal::Bool(b), true)) = self.rf_eval_ct(arena, c, ec, lim)
            {
                if b {
                    fallback = body;
                    break;
                }
                continue;
            }
            live.push((bind, c, body));
        }
        (live, fallback)
    }

    pub(super) fn rf_prune_match(
        &self,
        mi: usize,
        cv: &CtVal,
        arms: &[MatchArm],
    ) -> Option<Vec<StmtId>> {
        for a in arms {
            if self.rf_match_pat(mi, cv, &a.pat)? {
                return Some(a.body.clone());
            }
        }
        Some(Vec::new())
    }
}
