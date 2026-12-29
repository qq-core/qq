use super::*;

impl Checker<'_> {
    pub(in crate::check) fn expr_globals(
        &self, arena: &Arena, id: ExprId, sc: &SCtx, st: &State, out: &mut FxSet<u32>
    ) {
        if let Some(ExprRes::Global(gid)) = self.expr_res.get(&id) { out.insert(gid.0); return; }
        match arena.get_expr(id).0 {
            Expr::Ident(n) if self.is_local_expr(id) => {
                if let Some(v) = sc.lookup(n) && let Some(gs) = st.glob_alias.get(&v) {
                    out.extend(gs.iter().copied());
                }
            }
            Expr::AddrOf(i) | Expr::Cast { inner: i, .. } | Expr::Try(i) | Expr::Field { base: i, .. }
            | Expr::Index { base: i, .. } | Expr::Slice { base: i, .. } | Expr::Deref(i) =>
                self.expr_globals(arena, *i, sc, st, out),
            Expr::Coalesce { lhs, rhs } | Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } => {
                self.expr_globals(arena, *lhs, sc, st, out);
                self.expr_globals(arena, *rhs, sc, st, out);
            }
            Expr::ArrayLit(es) => for &e in es { self.expr_globals(arena, e, sc, st, out); },
            Expr::StructLit { fields, .. } => for f in fields { self.expr_globals(arena, f.value, sc, st, out); },
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                for b in [then_body.as_slice(), else_body.as_slice()] { self.tail_globals(arena, b, sc, st, out); }
                for (_, _, b) in elifs { self.tail_globals(arena, b, sc, st, out); }
            }
            Expr::MatchExpr { arms, .. } => for a in arms { self.tail_globals(arena, &a.body, sc, st, out); },
            Expr::Catch { inner, arms, .. } => {
                self.expr_globals(arena, *inner, sc, st, out);
                for a in arms { self.tail_globals(arena, &a.body, sc, st, out); }
            }
            Expr::Trust { body, .. } => self.tail_globals(arena, body, sc, st, out),
            _ => {}
        }
    }

    fn tail_globals(&self, arena: &Arena, body: &[StmtId], sc: &SCtx, st: &State, out: &mut FxSet<u32>) {
        if let Some(&s) = body.last() && let Stmt::Expr(e) = arena.get_stmt(s).0 {
            self.expr_globals(arena, *e, sc, st, out);
        }
    }

    pub(in crate::check) fn bind_globals(
        &self, arena: &Arena, vid: VarId, val: ExprId, sum: &SafetySummaries, sc: &SCtx, st: &mut State
    ) {
        self.note_const_view(vid, self.expr_ty[val.0 as usize], st);
        self.bind_field(arena, vid, val, sum, sc, st);
        if self.globals.is_empty() || self.is_ty(val, |t| matches!(t, Ty::Bool | Ty::Int { .. } | Ty::Float { .. })) {
            return;
        }
        let mut gs = FxSet::default();
        self.expr_globals(arena, val, sc, st, &mut gs);
        set_opt_map(&mut st.glob_alias, vid, gs);
        self.sync_glob_alias(vid, st);
    }
}
