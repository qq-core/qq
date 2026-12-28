use super::collect::Checker;
use super::fx::{FnCtx, NO_TY};
use super::numeric::Rank;
use super::safety_state::{Dest, OwnerPair, SCtx, State, VarId};
use super::safety_sum::SafetySummaries;
use super::safety_util::is_escape_ty;
use super::stmt::IfParts;
use super::*;
use crate::span::Level;

pub(super) fn pat_binds(pat: &Pattern) -> bool {
    match pat {
        Pattern::Or(ps) => ps.iter().any(pat_binds),
        Pattern::Variant { binds, .. } => binds.iter().any(|b| b != "_"),
        _ => false,
    }
}

impl Checker<'_> {
    // Named places transfer on the binding arm. A compound value must instead
    // move at its producer, while the chosen operand is still known.
    pub(super) fn binding_dest(&self, arena: &Arena, id: ExprId, bind: bool, sum: &SafetySummaries) -> Dest {
        if bind && matches!(arena.get_expr(id).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. }
            | Expr::Try(_) | Expr::Catch { .. } | Expr::Coalesce { .. } | Expr::Trust { .. } | Expr::Call { .. })
            && sum.is_move_expr(&self.types, &self.expr_ty, id) { Dest::Move } else { Dest::Read }
    }

    pub(super) fn best_array_elem(&self, arena: &Arena, ctx: &FnCtx, elems: &[ExprId]) -> usize {
        let (mut best, mut br) = (0, self.rank(arena, ctx, elems[0]));
        for (i, &el) in elems.iter().enumerate().skip(1) {
            if br == Rank::Fixed { break; }
            let r = self.rank(arena, ctx, el);
            if r > br { br = r; best = i; }
        }
        best
    }

    fn block_rank(&self, arena: &Arena, ctx: &FnCtx, body: &[StmtId], has_bind: bool) -> Option<Rank> {
        if self.stmts_diverge(arena, body) { return None; }
        if !has_bind && let [sid] = body && let Stmt::Expr(e) = arena.get_stmt(*sid).0 {
            return Some(self.arm_rank(arena, ctx, *e));
        }
        Some(Rank::Fixed)
    }

    fn best_if_branch(&self, arena: &Arena, ctx: &FnCtx, p: &IfParts<'_>) -> usize {
        let Some(mut br) = self.block_rank(arena, ctx, p.then_body, p.cond_bind.is_some()) else { return 0 };
        if br == Rank::Fixed { return 0; }
        let mut best = 0;
        for (i, (eb, _, ebody)) in p.elifs.iter().enumerate() {
            if let Some(r) = self.block_rank(arena, ctx, ebody, eb.is_some()) && r > br {
                br = r; best = i + 1;
                if br == Rank::Fixed { return best; }
            }
        }
        if let Some(r) = self.block_rank(arena, ctx, p.else_body, false) && r > br { p.elifs.len() + 1 } else { best }
    }

    // Read only a qualified unit variant. Checking its arm early can change
    // which local generic enum instance a shorthand resolves to.
    fn qualified_enum_arm(&self, arena: &Arena, ctx: &FnCtx, body: &[StmtId], shorthand: &str) -> Option<EnumId> {
        let [sid] = body else { return None };
        let Stmt::Expr(value) = arena.get_stmt(*sid).0 else { return None };
        let Expr::Field { base, name: variant } = arena.get_expr(*value).0 else { return None };
        if super::reflect::is_any_type_prop(variant) { return None; }
        let Expr::Field { base: module, name } = arena.get_expr(*base).0 else { return None };
        let (mi, _) = self.as_mod_prefix(arena, ctx, *module, name)?;
        if self.hidden(ctx.module, mi, name) { return None; }
        let eid = *self.enum_map[mi].get(name)?;
        let en = &self.types.enums[eid.0 as usize];
        let unit = |variant: &str| en.variant_index(variant).is_some_and(|i| en.variants[i].fields.is_empty());
        (unit(variant) && unit(shorthand)).then_some(eid)
    }

    fn enum_branch_hint<'a>(
        &mut self, arena: &Arena, ctx: &FnCtx, body: &[StmtId], mut peers: impl Iterator<Item = &'a [StmtId]>,
    ) -> Option<TyId> {
        let [sid] = body else { return None };
        let Stmt::Expr(value) = arena.get_stmt(*sid).0 else { return None };
        let Expr::DotIdent(name) = arena.get_expr(*value).0 else { return None };
        if self.resolve_dot_variant(ctx.module, name, None).is_some() { return None; }
        let eid = peers.find_map(|peer| self.qualified_enum_arm(arena, ctx, peer, name))?;
        Some(self.types.intern(Ty::Enum(eid)))
    }

    fn branch_inferred_hint(&self, ctx: &FnCtx, required: bool, ty: TyId) -> Option<TyId> {
        // During reporting, an error hint suppresses follow-on diagnostics.
        (required && ty != self.types.void && (ty != self.types.error || ctx.report)).then_some(ty)
    }

    pub(super) fn check_guard_exit(&mut self, arena: &Arena, at: Span, body: &[StmtId], before: usize) {
        if !self.diags.items[before..].iter().any(|d| d.level == Level::Error) && !self.stmts_diverge(arena, body) {
            self.diags.error("E018", at, "guard 'else' block can fall through. Exit on every path");
        }
    }

    pub(super) fn check_if(&mut self, arena: &Arena, ctx: &mut FnCtx, p: &IfParts<'_>, tail_exp: Option<TyId>, stmt_id: Option<StmtId>) -> TyId {
        let ct = self.check_cond(arena, ctx, p.cond, p.cond_bind.as_deref(), tail_exp);
        let req_c = stmt_id.is_none() || tail_exp.is_some_and(|t| t != self.types.void) || ctx.in_inf_ret_tail;
        let strict_void = stmt_id.is_none() || tail_exp.is_some_and(|t| t != self.types.void);
        let best = if tail_exp.is_none() && req_c && !p.else_body.is_empty() { self.best_if_branch(arena, ctx, p) } else { 0 };
        if best > 0 {
            let ects: Vec<_> = p.elifs.iter().map(|(eb, ec, _)| self.check_cond(arena, ctx, *ec, eb.as_deref(), None)).collect();
            let bspan = if best <= p.elifs.len() { arena.get_expr(p.elifs[best - 1].1).1 } else { arena.get_expr(p.cond).1 };
            let bbody = if best <= p.elifs.len() { p.elifs[best - 1].2.as_slice() } else { p.else_body };
            ctx.push_scope();
            if best <= p.elifs.len() && let Some(bn) = &p.elifs[best - 1].0 { ctx.define(bn, self.types.unwrap_opt(ects[best - 1]).unwrap_or(ects[best - 1])); }
            let bt0 = self.check_block(arena, ctx, bbody, None);
            let mut res = optional_branch::Join::new(self, arena, bt0, bbody, true);
            ctx.pop_scope();
            let seed = (res.ty != self.types.void && res.ty != self.types.error).then_some(res.ty);
            ctx.push_scope();
            if let Some(bn) = p.cond_bind {
                let bt = self.types.unwrap_opt(ct).unwrap_or(ct);
                ctx.define(bn, bt);
                if ctx.report && let Some(sid) = stmt_id { self.stmt_var_ty.insert(sid, bt); }
            }
            let texp = seed.and_then(|s| self.arm_exp_block(arena, ctx, p.then_body, p.cond_bind.is_some(), s, true));
            let th = self.check_block(arena, ctx, p.then_body, res.hint(self, arena, p.then_body, texp));
            ctx.pop_scope();
            res = res.include(self, arena, ctx, th, p.then_body, (req_c, strict_void), bspan);
            for (i, ((eb, ec, ebody), ect)) in p.elifs.iter().zip(ects).enumerate() {
                if i + 1 == best { continue; }
                ctx.push_scope();
                if let Some(bn) = eb { ctx.define(bn, self.types.unwrap_opt(ect).unwrap_or(ect)); }
                let exp = res.seed(seed).and_then(|s| self.arm_exp_block(arena, ctx, ebody, eb.is_some(), s, true));
                let et = self.check_block(arena, ctx, ebody, res.hint(self, arena, ebody, exp));
                ctx.pop_scope();
                res = res.include(self, arena, ctx, et, ebody, (req_c, strict_void), arena.get_expr(*ec).1);
            }
            if best <= p.elifs.len() {
                ctx.push_scope();
                let exp = res.seed(seed).and_then(|s| self.arm_exp_block(arena, ctx, p.else_body, false, s, true));
                let et = self.check_block(arena, ctx, p.else_body, res.hint(self, arena, p.else_body, exp));
                ctx.pop_scope();
                res = res.include(self, arena, ctx, et, p.else_body, (req_c, strict_void), arena.get_expr(p.cond).1);
            }
            return res.finish(self, arena, if_bodies(p));
        }
        ctx.push_scope();
        if let Some(bn) = p.cond_bind {
            let bt = self.types.unwrap_opt(ct).unwrap_or(ct);
            ctx.define(bn, bt);
            if ctx.report && let Some(sid) = stmt_id { self.stmt_var_ty.insert(sid, bt); }
        }
        let infer = req_c && !p.else_body.is_empty() && optional_branch::can_infer(ctx, tail_exp);
        let hint = optional_branch::tail_hint(self, arena, p.then_body, tail_exp, infer);
        let th = self.check_block(arena, ctx, p.then_body, hint);
        let mut res = optional_branch::Join::new(self, arena, th, p.then_body, infer);
        ctx.pop_scope();
        let mut leading_exits = res.div;
        for (i, (eb, ec, ebody)) in p.elifs.iter().enumerate() {
            let ect = self.check_cond(arena, ctx, *ec, eb.as_deref(), None);
            let exp = tail_exp.or_else(|| self.branch_inferred_hint(ctx, req_c, res.ty));
            let exp = if exp.is_none() && req_c && leading_exits && !p.else_body.is_empty() {
                let peers = p.elifs[i + 1..].iter().filter_map(|(bind, _, body)| bind.is_none().then_some(body.as_slice()));
                self.enum_branch_hint(arena, ctx, ebody, peers.chain(std::iter::once(p.else_body)))
            } else { exp };
            ctx.push_scope();
            if let Some(bn) = eb { ctx.define(bn, self.types.unwrap_opt(ect).unwrap_or(ect)); }
            let exp = if tail_exp.is_none() && !p.else_body.is_empty() {
                exp.and_then(|s| self.arm_exp_block(arena, ctx, ebody, eb.is_some(), s, false))
            } else { exp };
            let et = self.check_block(arena, ctx, ebody, res.hint(self, arena, ebody, exp));
            ctx.pop_scope();
            res = res.include(self, arena, ctx, et, ebody, (req_c, strict_void), arena.get_expr(*ec).1);
            leading_exits &= res.div;
        }
        if p.else_body.is_empty() {
            if ctx.report && stmt_id.is_none() && self.check_nonnull_ty(res.ty) {
                let msg = format!(
                    "'if' expression of non-null type '{}' requires an 'else' branch",
                    self.types.display(res.ty),
                );
                self.diags.error("E116", arena.get_expr(p.cond).1, msg);
            }
            self.types.void
        } else {
            ctx.push_scope();
            let exp = tail_exp.or_else(|| self.branch_inferred_hint(ctx, req_c, res.ty).and_then(
                |s| self.arm_exp_block(arena, ctx, p.else_body, false, s, false),
            ));
            let et = self.check_block(arena, ctx, p.else_body, res.hint(self, arena, p.else_body, exp));
            ctx.pop_scope();
            res.include(self, arena, ctx, et, p.else_body, (req_c, strict_void), arena.get_expr(p.cond).1)
                .finish(self, arena, if_bodies(p))
        }
    }

    pub(super) fn check_match(&mut self, arena: &Arena, ctx: &mut FnCtx, scrut: ExprId, arms: &[MatchArm], tail_exp: Option<TyId>, is_expr: bool) -> TyId {
        let before = self.diags.items.len();
        let st0 = self.check_expr(arena, ctx, scrut, None);
        let st = match *self.types.get(st0) { Ty::Ptr { inner, .. } if matches!(self.types.get(inner), Ty::Enum(_)) => inner, _ => st0 };
        let req_c = is_expr || tail_exp.is_some_and(|t| t != self.types.void) || ctx.in_inf_ret_tail;
        let strict_void = is_expr || tail_exp.is_some_and(|t| t != self.types.void);
        let mut best = 0;
        if tail_exp.is_none() && req_c && arms.len() > 1
            && let Some(mut br) = self.block_rank(arena, ctx, &arms[0].body, pat_binds(&arms[0].pat)) && br < Rank::Fixed
        {
            for (i, arm) in arms.iter().enumerate().skip(1) {
                if let Some(r) = self.block_rank(arena, ctx, &arm.body, pat_binds(&arm.pat)) && r > br {
                    br = r; best = i;
                    if br == Rank::Fixed { break; }
                }
            }
        }
        let infer = req_c && optional_branch::can_infer(ctx, tail_exp);
        let mut res = optional_branch::Join::new(self, arena, self.types.void, &[], infer);
        res.div = true;
        if best > 0 {
            let ba = &arms[best];
            ctx.push_scope();
            self.check_pattern(ctx, st, &ba.pat, ba.span, true);
            let at = self.check_block(arena, ctx, &ba.body, None);
            ctx.pop_scope();
            res = optional_branch::Join::new(self, arena, at, &ba.body, infer);
        }
        let seed = (best > 0 && res.ty != self.types.void && res.ty != self.types.error).then_some(res.ty);
        let mut leading_exits = best == 0;
        for (i, arm) in arms.iter().enumerate() {
            if best > 0 && i == best { continue; }
            let hint = if leading_exits && i != 0 && req_c && tail_exp.is_none() {
                let peers = arms[i + 1..].iter().filter_map(|a| (!pat_binds(&a.pat)).then_some(a.body.as_slice()));
                self.enum_branch_hint(arena, ctx, &arm.body, peers)
            } else { None };
            ctx.push_scope();
            self.check_pattern(ctx, st, &arm.pat, arm.span, true);
            let exp = if let Some(s) = res.seed(seed) {
                self.arm_exp_block(arena, ctx, &arm.body, pat_binds(&arm.pat), s, true)
            } else { tail_exp.or_else(|| self.branch_inferred_hint(ctx, req_c, res.ty).and_then(
                |s| if self.types.is_int(s) { self.arm_exp_block(arena, ctx, &arm.body, pat_binds(&arm.pat), s, false) }
                    else { Some(s) },
            )).or(hint) };
            let at = self.check_block(arena, ctx, &arm.body, res.hint(self, arena, &arm.body, exp));
            ctx.pop_scope();
            res = res.include(self, arena, ctx, at, &arm.body, (req_c, strict_void), arm.span);
            leading_exits &= res.div;
        }
        let res = res.finish(self, arena, arms.iter().map(|arm| arm.body.as_slice()));
        if !ctx.report { return res; }
        let diags = &mut self.diags.items[before..];
        if diags.iter().any(|d| d.level == Level::Error) {
            match_body::hint(self.sm, arena, arms, &self.expr_ty, self.types.void, self.types.error, diags);
            let void_or_error = [self.types.void, self.types.error];
            if !strict_void && (!req_c || void_or_error.contains(&res)
                && ctx.inferred_ret.is_none_or(|ty| void_or_error.contains(&ty)))
            { Self::hint_empty_match_arms(arena, arms, diags); }
            return res;
        }
        if let Ty::Enum(eid) = *self.types.get(st) {
            let en = &self.types.enums[eid.0 as usize];
            if en.non_exhaustive && en.module != ctx.module {
                if !arms.iter().any(|a| super::safety_util::covers(&a.pat, None)) {
                    let msg = format!("match on '@non_exhaustive' enum '{}' requires '_' outside its defining module", self.types.display(st));
                    self.diags.error("E116", arena.get_expr(scrut).1, msg);
                }
                return res;
            }
        }
        let rt = if infer && self.types.is_opt(res) { res } else { tail_exp.unwrap_or(res) };
        let nonnull = req_c && self.check_nonnull_ty(rt);
        if (nonnull || matches!(self.types.get(st), Ty::Enum(_))) && !super::safety_util::match_is_exhaustive(&self.types, st, arms) {
            let msg = if nonnull {
                format!("non-exhaustive match producing non-null type '{}'", self.types.display(rt))
            } else {
                format!("non-exhaustive match on enum '{}' (cover all variants or add '_')", self.types.display(st))
            };
            self.diags.error("E116", arena.get_expr(scrut).1, msg);
        }
        res
    }

    fn hint_empty_match_arms(arena: &Arena, arms: &[MatchArm], diags: &mut [crate::span::Diag]) {
        for arm in arms {
            let [stmt] = arm.body.as_slice() else { continue; };
            let (Stmt::Expr(e), _) = arena.get_stmt(*stmt) else { continue; };
            let (Expr::Ident(name), span) = arena.get_expr(*e) else { continue; };
            if name != "_" { continue; }
            for d in diags.iter_mut().filter(|d| {
                d.code == "E108" && d.span == span && d.msg == "undefined identifier '_'"
            }) {
                d.msg.push_str(" (replace the whole arm body with '{}' on the header line)");
            }
        }
    }

    // Only a plain constant can stand in for a missing variant. A leading dot
    // or payload binding is always an explicit variant pattern.
    fn pattern_const(&mut self, ctx: &FnCtx, st: TyId, name: &str, span: Span) -> bool {
        let ty = if let Some((prefix, nm)) = name.split_once('.') {
            let Some(mi) = self.lookup_member_mod(ctx.module, prefix, nm) else { return false };
            let Some(&(ty, _, _)) = self.consts[mi].get(nm) else { return false };
            if !self.check_privacy(ctx.module, mi, nm, span, ctx.report) { return true; }
            ty
        } else {
            match self.lookup_const_val(ctx.module, name, span, ctx.report) {
                Ok(Some((ty, _, _))) => ty,
                Ok(None) => return false,
                Err(()) => return true, // Already diagnosed ambiguity.
            }
        };
        if let Ty::Enum(eid) = *self.types.get(st) {
            if self.types.enums[eid.0 as usize].is_tagged || (ty != st && !self.types.is_int(ty)) {
                self.diags.error("E116", span, format!("constant '{name}' cannot match this enum"));
            }
        } else if ty == self.types.str_ {
            let ok = matches!(*self.types.get(st), Ty::Str | Ty::Bytes)
                || matches!(*self.types.get(st), Ty::Slice { inner: e, .. } | Ty::Array { inner: e, .. } if e == self.types.u8_);
            if !ok { self.diags.error("E116", span, format!("string constant '{name}' cannot match '{}'", self.types.display(st))); }
        } else if matches!(*self.types.get(st), Ty::Str | Ty::Bytes) {
            self.diags.error("E116", span, format!("non-string constant '{name}' cannot match '{}'", self.types.display(st)));
        }
        true
    }

    fn check_pattern(&mut self, ctx: &mut FnCtx, scrut_ty: TyId, pat: &Pattern, span: Span, bind: bool) {
        match pat {
            Pattern::Or(ps) => {
                let before = self.diags.items.len();
                let optional = self.types.is_opt(scrut_ty);
                let mut seen_optional = false;
                for (i, p) in ps.iter().enumerate() {
                    let optional_variant = optional && matches!(p, Pattern::Variant { binds, .. } if !binds.is_empty());
                    if optional_variant {
                        if seen_optional { continue; }
                        seen_optional = true;
                    }
                    self.check_pattern(ctx, scrut_ty, p, span, bind && (i == 0 || optional_variant));
                }
                if ctx.report && self.diags.items.len() == before && let Ty::Enum(eid) = *self.types.get(scrut_ty) {
                    let en = &self.types.enums[eid.0 as usize];
                    if ps.windows(2).any(|w| !same_bindings(&w[0], &w[1], en)) {
                        self.diags.error("E116", span, "match alternatives must bind the same names with the same types");
                    }
                }
            }
            Pattern::Variant { name, dot, binds } => {
                if let Ty::Enum(eid) = *self.types.get(scrut_ty) {
                    if let Some(vidx) = self.types.enums[eid.0 as usize].variant_index(name) {
                        let fields = &self.types.enums[eid.0 as usize].variants[vidx].fields;
                        let nf = fields.len();
                        if ctx.report && !binds.is_empty() && binds.len() != nf {
                            self.diags.error("E111", span, format!("variant '{name}' has {nf} field(s), pattern binds {}", binds.len()));
                        }
                        for (i, b) in binds.iter().enumerate() {
                            if b == "_" { continue; }
                            if ctx.report && binds[..i].contains(b) {
                                self.diags.error("E116", span, format!("duplicate pattern binding '{b}'"));
                            }
                            if bind { ctx.define(b, fields.get(i).map_or(self.types.error, |f| f.1)); }
                        }
                    } else if ctx.report && (*dot || !binds.is_empty() || !self.pattern_const(ctx, scrut_ty, name, span)) {
                        self.diags.error("E107", span, format!("unknown enum variant '{name}'"));
                    }
                } else if !binds.is_empty() && let Ty::Opt(payload) = *self.types.get(scrut_ty) {
                    if ctx.report {
                        self.diags.error("E107", span, format!(
                            "cannot match optional '{}' with a variant pattern (use 'if value = optional:' and handle 'none' with 'else:')",
                            self.types.display(scrut_ty),
                        ));
                    }
                    // An optional has one payload regardless of the invalid variant name.
                    if bind {
                        let ty = if binds.len() == 1 { payload } else { self.types.error };
                        for b in binds.iter().filter(|b| *b != "_") { ctx.define(b, ty); }
                    }
                } else if ctx.report && scrut_ty != self.types.error {
                    let explicit_variant = *dot || !binds.is_empty();
                    if explicit_variant || !self.pattern_const(ctx, scrut_ty, name, span) {
                        let msg = if explicit_variant || name.contains('.') {
                            format!("variant pattern '{name}' cannot match '{}'", self.types.display(scrut_ty))
                        } else { format!("unknown constant '{name}' in match pattern") };
                        self.diags.error("E107", span, msg);
                    }
                }
            }
            Pattern::Range { .. } => if ctx.report && scrut_ty != self.types.error && !self.types.is_int(scrut_ty) {
                self.diags.error("E116", span, "range pattern requires integer or byte scrutinee");
            },
            Pattern::Bool(_) => {
                if ctx.report && scrut_ty != self.types.error && scrut_ty != self.types.bool_ {
                    self.diags.error("E116", span, "boolean pattern requires bool scrutinee");
                }
            }
            Pattern::Int(_) | Pattern::Char(_) | Pattern::Str(_) => {
                if ctx.report && let Ty::Enum(eid) = *self.types.get(scrut_ty)
                    && (matches!(pat, Pattern::Str(_)) || self.types.enums[eid.0 as usize].is_tagged)
                {
                    self.diags.error("E116", span, "literal pattern cannot match this enum");
                }
            }
            Pattern::Wild => {}
        }
    }

    // Keep the caller's identity across copies of borrowed enum payload pointers.
    pub(super) fn track_enum_param(&self, sum: &SafetySummaries, st: &mut State, vid: VarId, ty: TyId) {
        let et = match *self.types.get(ty) { Ty::Ptr { inner, .. } => inner, _ => ty };
        if matches!(self.types.get(et), Ty::Enum(_)) && (et != ty || !sum.is_owning_ty(&self.types, et))
            && super::safety_arena::ty_has_mut_owning_ptr(&self.types, sum, et, &mut Vec::new())
        {
            st.borrows.entry(vid).or_default().insert(vid);
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn bind_pat(&mut self, arena: &Arena, arm: super::implicit::Arm, a: &MatchArm, sty: TyId, sum: &SafetySummaries,
                            sc: &mut SCtx, st: &mut State, esc: bool, pa: bool, own: &OwnerPair, root: Option<VarId>) {
        use super::implicit::Binding;
        if sty == NO_TY { return; }
        let Some((eid, borrowed)) = self.types.enum_id_of(sty) else {
            return self.drop_match_scrutinee(arena, sc, st, sum, arm, a.span, own);
        };
        let alts = match &a.pat { Pattern::Or(ps) => ps.as_slice(), p => std::slice::from_ref(p) };
        let Some(first) = alts.first() else { return };
        let readonly = borrowed && self.is_const_rooted(arena, arm.0, sum, sc);
        let en = &self.types.enums[eid.0 as usize];
        let takes = !borrowed && binding_layout(first, en).any(|(b, t)| b != "_" && sum.is_move_ty(&self.types, t));
        if takes {
            // A wildcard keeps its owner. Transfer only when this arm extracts a payload.
            sc.auto.arm = Some(arm);
            self.consume_place(arena, arm.0, sum, sc, st);
            sc.auto.arm = None;
        }
        let en = &self.types.enums[eid.0 as usize];
        let mut owners_to_bind = Vec::new();
        let mut bad_interior = false;
        bindings(first, en, &mut |i, b, ty| {
            let bv = sc.def_var((8 + i as u32, a.span.start), b);
            sc.splits.set_depth(bv, sc.splits.depth + 1);
            if sum.is_move_ty(&self.types, ty) {
                if borrowed {
                    if !sc.in_trust && !sc.fn_has_mem && super::safety::thread::has_interior_mut(&self.types, self.mod_meta(), ty, &mut Vec::new()) {
                        bad_interior = true;
                    }
                    sc.match_owners.push((bv, readonly));
                } else if sum.is_owning_ty(&self.types, ty) { owners_to_bind.push((i, bv, ty)); }
            } else if !is_escape_ty(&self.types, ty, &mut Vec::new()) {
                st.bind(bv, false, false, OwnerPair::default());
                return;
            }
            let mut owners = own.clone();
            if owners.0.is_empty() && let Some(v) = root && let Ty::Ptr { inner, .. } = *self.types.get(ty)
                && sum.is_owning_ty(&self.types, inner) { owners.0.insert(v); }
            st.bind(bv, esc, pa, owners);
            self.note_const_view(bv, ty, st);
        });
        if bad_interior { self.emit_e123(sc, arm.0, a.span, "cannot borrow interior-mutable payload by value through pointer".into()); }
        if !takes { return self.drop_match_scrutinee(arena, sc, st, sum, arm, a.span, own); }
        let en = &self.types.enums[eid.0 as usize];
        let mut skipped = Vec::new();
        ignored(&a.pat, en, |j, i, t| {
            if sum.is_owning_ty(&self.types, t) { skipped.push((j, i, t)); }
        });
        for (j, i, ty) in skipped {
            if self.closes_borrow(sum, ty) { self.check_live_borrow(sc, st, arm.0, a.span, own.0.iter().copied()); }
            self.drop_ignored(arena, sc, st, sum, Binding::Ignored(arm, j, i), ty, a.span);
        }
        for (i, v, ty) in owners_to_bind { self.track_local(sc, st, sum, Binding::Payload(arm, i), v, ty, a.span, true); }
    }
}

pub(super) fn ignored(pat: &Pattern, en: &EnumInfo, mut visit: impl FnMut(usize, usize, TyId)) {
    let alts = match pat { Pattern::Or(ps) => ps.as_slice(), p => std::slice::from_ref(p) };
    for (j, p) in alts.iter().enumerate() {
        for (i, (name, ty)) in binding_layout(p, en).enumerate() {
            if name == "_" { visit(j, i, ty); }
        }
    }
}

fn same_bindings(a: &Pattern, b: &Pattern, en: &EnumInfo) -> bool {
    let named = |p| binding_layout(p, en).filter(|(n, _)| *n != "_");
    named(a).count() == named(b).count() && named(a).all(|x| named(b).any(|y| x == y))
}

pub(super) fn binding_layout<'a>(p: &'a Pattern, en: &'a EnumInfo) -> impl Iterator<Item = (&'a str, TyId)> {
    let mut names: &[String] = &[];
    let mut fields: &[(String, TyId, u64)] = &[];
    if let Pattern::Variant { name, binds, .. } = p && let Some(vi) = en.variant_index(name) {
        names = binds;
        fields = &en.variants[vi].fields;
    }
    names.iter().zip(fields).map(|(b, (_, ty, _))| (b.as_str(), *ty))
}

pub(super) fn bindings(p: &Pattern, en: &EnumInfo, f: &mut impl FnMut(usize, &str, TyId)) {
    // Equivalent bindings are installed once, just as in MIR lowering.
    let p = match p { Pattern::Or(ps) => ps.first().unwrap_or(p), _ => p };
    for (i, (b, ty)) in binding_layout(p, en).enumerate() { if b != "_" { f(i, b, ty); } }
}

mod match_body;
mod optional_branch;
mod peer;

fn if_bodies<'a>(p: &IfParts<'a>) -> impl Iterator<Item = &'a [StmtId]> {
    std::iter::once(p.then_body).chain(p.elifs.iter().map(|(_, _, body)| body.as_slice()))
        .chain(std::iter::once(p.else_body))
}
