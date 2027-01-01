//! Rank numeric operands without checking an arm or instantiating a call.
use super::*;
use crate::check::patterns;
use std::cell::Cell;

type ArmPattern<'a> = (&'a Pattern, Option<&'a EnumInfo>);

enum Tail<'a> {
    Expr(&'a Expr),
    Stmt(&'a Stmt),
}

enum Callee<'a> {
    Generic(&'a FnDecl),
    Typed(TyId),
}

// One comparison can follow the same initializer through many paths.
// Reuse recent types by definition and whether the payload is needed.
#[derive(Default)]
struct Bindings {
    visits: Cell<u16>,
    saved: Cell<usize>,
    recent: [Cell<Option<(StmtId, bool, TyId)>>; 4],
}

#[derive(Clone, Copy, Default)]
struct Scope<'a> {
    parent: Option<&'a Scope<'a>>,
    bind: Option<(&'a str, TyId)>,
    pattern: Option<ArmPattern<'a>>,
    prefix: &'a [StmtId],
    optional: bool,
    bindings: Option<&'a Bindings>,
}

#[derive(Clone, Copy)]
struct Site<'a> {
    arena: &'a Arena,
    ctx: &'a FnCtx,
    scope: &'a Scope<'a>,
}

fn scalar_name(ty: Option<&TypeExpr>, optional: bool) -> Option<&String> {
    let mut ty = ty?;
    if optional {
        while let TypeExpr::Opt(inner) = ty { ty = inner; }
    }
    if let TypeExpr::Named(n) = ty { Some(n) } else { None }
}

fn binds(pat: &Pattern, name: &str) -> bool {
    match pat {
        Pattern::Or(ps) => ps.iter().any(|p| binds(p, name)),
        Pattern::Variant { binds, .. } => binds.iter().any(|n| n == name),
        _ => false,
    }
}

impl Checker<'_> {
    // A shadow with unknown type still hides an outer constant or module.
    fn binding(&self, site: Site<'_>, name: &str, depth: u8, payload: bool) -> Option<TyId> {
        let Site { arena, ctx, scope } = site;
        let unknown = self.types.error;
        if depth > 32 { return Some(unknown); }
        for (i, &s) in scope.prefix.iter().enumerate() {
            match arena.get_stmt(s).0 {
                Stmt::DeclVar { name: n, ty, .. } if n == name => {
                    return Some(self.float_decl(ctx, ty.as_ref(), payload).unwrap_or(unknown));
                }
                Stmt::Assign { target, op, value }
                    if matches!(arena.get_expr(*target).0, Expr::Ident(n) if n == name) => {
                    // Only a new binding takes its width from the initializer.
                    let outer = Scope { prefix: &[], ..*scope };
                    let existing = self.binding(Site { scope: &outer, ..site }, name, depth + 1, payload);
                    if let Some(t) = existing.or_else(|| ctx.lookup(name)) { return Some(t); }
                    if *op != AssignOp::Set || self.is_value_ident(ctx, name) { return Some(unknown); }
                    let memo = scope.bindings?;
                    for entry in &memo.recent {
                        if let Some((id, mode, ty)) = entry.get() && id == s && mode == payload { return Some(ty); }
                    }
                    let visits = memo.visits.get();
                    if visits == 256 { return Some(unknown); }
                    memo.visits.set(visits + 1);
                    let before = Scope { prefix: &scope.prefix[..i], ..*scope };
                    let init = Site { scope: &before, ..site };
                    let ty = self.source_type(init, *value, depth + 1, payload).unwrap_or(unknown);
                    if ty != unknown {
                        let next = memo.saved.get();
                        memo.recent[next % memo.recent.len()].set(Some((s, payload, ty)));
                        memo.saved.set(next + 1);
                    }
                    return Some(ty);
                }
                Stmt::UseBind { name: n, .. } if n == name => {}
                Stmt::Unpack { names, .. } if names.iter().any(|n| n == name) => {}
                Stmt::With(_) => {}
                _ => continue,
            }
            return Some(unknown);
        }
        if let Some((pat, en)) = scope.pattern && binds(pat, name) {
            let mut result = unknown;
            if let Some(en) = en {
                patterns::bindings(pat, en, &mut |_, n, ty| {
                    if n == name { result = ty; }
                });
            }
            return Some(result);
        }
        if let Some((binder, ty)) = scope.bind && binder == name {
            return Some(ty);
        }
        self.binding(Site { scope: scope.parent?, ..site }, name, depth, payload)
    }
}

impl Rank {
    pub(super) fn float_or_fixed(self) -> Self {
        if self >= Rank::Float { self } else { Rank::Fixed }
    }

    fn join(self, rhs: Self, cmp: bool) -> Self {
        let high = self.max(rhs);
        let low = self.min(rhs);
        if cmp && high == Rank::Fixed && (Rank::Float..Rank::Fixed).contains(&low) {
            return Rank::BranchFloat;
        }
        high.max(Rank::IntExpr)
    }
}

impl Checker<'_> {
    pub(in crate::check) fn rank(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> Rank {
        self.rank_depth(arena, ctx, id, 0, None)
    }

    // Check the inner group at its own width before widening its result.
    pub(in crate::check) fn float_tail(
        &self, arena: &Arena, ctx: &FnCtx, id: ExprId, goal: Option<TyId>,
    ) -> Option<TyId> {
        match arena.get_expr(id).0 {
            Expr::Call { .. } => goal.or(Some(self.types.f64_)),
            Expr::IfExpr { .. } | Expr::MatchExpr { .. } | Expr::Binary { .. } | Expr::Unary { .. }
            | Expr::Trust { .. } | Expr::Coalesce { .. } | Expr::Catch { .. } | Expr::Try(_)
                if goal.is_some_and(|t| self.types.is_float(t)) =>
                    self.float_goal(self.comparison_rank(arena, ctx, id), goal),
            _ => goal,
        }
    }

    pub(in crate::check) fn float_stmt_tail(
        &self, arena: &Arena, ctx: &FnCtx, st: &Stmt, goal: Option<TyId>,
    ) -> Option<TyId> {
        if ctx.tail_mode & MODE_FLOAT != MODE_FLOAT || !goal.is_some_and(|t| self.types.is_float(t))
            || !matches!(st, Stmt::If { .. } | Stmt::Match { .. } | Stmt::Trust { .. })
        {
            return goal;
        }
        let bindings = Bindings::default();
        let scope = Scope { bindings: Some(&bindings), ..Scope::default() };
        self.float_goal(self.flow_rank(arena, ctx, Tail::Stmt(st), 0, Some(&scope)), goal)
    }

    fn float_goal(&self, rank: Rank, goal: Option<TyId>) -> Option<TyId> {
        match rank {
            Rank::Narrow => Some(self.types.f32_),
            Rank::Wide => Some(self.types.f64_),
            Rank::BranchFloat => None,
            _ => goal,
        }
    }

    pub(in crate::check) fn float_arm_rank(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> Rank {
        self.scoped_rank(arena, ctx, id, 1)
    }

    pub(super) fn comparison_rank(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> Rank {
        self.scoped_rank(arena, ctx, id, 0)
    }

    fn scoped_rank(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, depth: u8) -> Rank {
        let bindings = Bindings::default();
        let scope = Scope { bindings: Some(&bindings), ..Scope::default() };
        self.rank_depth(arena, ctx, id, depth, Some(&scope))
    }

    // A substituted cast may spell its optional layers in syntax or in the resolved type.
    fn float_decl(&self, ctx: &FnCtx, ty: Option<&TypeExpr>, payload: bool) -> Option<TyId> {
        let name = scalar_name(ty, payload)?;
        self.types.scalar_by_name(name).or_else(|| ctx.type_subst.get(name).copied())
            .filter(|ty| self.types.is_float(self.types.unwrap_opts(*ty)))
    }

    fn rank_depth(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, depth: u8, scope: Option<&Scope<'_>>) -> Rank {
        if depth > 32 { return Rank::Fixed; }
        // Following syntax does not spend the comparison's lookup budget.
        // Zero marks the root, where a typed value still anchors its peer.
        let next = if scope.is_some() { depth.max(1) } else { depth + 1 };
        let expr = arena.get_expr(id).0;
        if let Some(scope) = scope.filter(|s| s.optional)
            && !matches!(expr, Expr::Catch { .. } | Expr::Coalesce { .. } | Expr::Try(_))
        {
            let site = Site { arena, ctx, scope };
            return match expr {
                Expr::None => Rank::IntExpr,
                Expr::Call { .. } => self.call_rank(site, expr, depth),
                Expr::Index { base, checked: true, .. } =>
                    self.index_type(site, *base, depth)
                        .map_or(Rank::Fixed, |t| self.value_rank(self.types.unwrap_opts(t))),
                Expr::Trust { .. } | Expr::IfExpr { .. } | Expr::MatchExpr { .. } => {
                    self.flow_rank(arena, ctx, Tail::Expr(expr), depth, Some(scope))
                }
                // An arm can be lifted to an optional by a peer that returns none.
                _ => {
                    if let Some(ty) = self.lookup_type(site, id, depth, true) {
                        return self.value_rank(self.types.unwrap_opts(ty));
                    }
                    let scalar = Scope { optional: false, ..*scope };
                    self.rank_depth(arena, ctx, id, next, Some(&scalar))
                }
            };
        }
        let non_num = |e: ExprId| matches!(arena.get_expr(e).0, Expr::None | Expr::DotIdent(_));
        let child = |e| self.rank_depth(arena, ctx, e, next, scope);
        match expr {
            Expr::Int(_) | Expr::None | Expr::DotIdent(_) => Rank::Positive,
            Expr::Float(_) => Rank::Float,
            Expr::Unary { op: UnOp::Neg, inner } => {
                let mut value = *inner;
                while let Expr::Unary { op: UnOp::Neg, inner } = arena.get_expr(value).0 { value = *inner; }
                if non_num(value) { return Rank::Fixed; }
                match child(value) {
                    Rank::Positive => Rank::Negative,
                    r => r,
                }
            }
            Expr::Binary { op: BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div, lhs, rhs }
                if !non_num(*lhs) && !non_num(*rhs) => {
                let left = child(*lhs);
                if scope.is_none() && left == Rank::Fixed { return left; }
                left.join(child(*rhs), scope.is_some())
            }
            Expr::Try(lhs) | Expr::Coalesce { lhs, .. } if let Some(parent) = scope => {
                // An optional contributes its payload. A fallible scalar keeps its width.
                let source = Scope { optional: true, ..*parent };
                let payload = self.rank_depth(arena, ctx, *lhs, next, Some(&source));
                let Expr::Coalesce { rhs, .. } = expr else { return payload };
                if payload != Rank::IntExpr { return payload; }
                let fallback = child(*rhs);
                if parent.optional { fallback } else { fallback.float_or_fixed() }
            }
            Expr::Catch { inner, arms, .. } => {
                let Some(parent) = scope else { return Rank::Fixed };
                // An inferred generic result can take its width from a handler.
                let success = child(*inner);
                if success != Rank::IntExpr { return success.float_or_fixed(); }
                let rank = arms.iter().fold(success, |r, arm| {
                    let bind = arm.bind.as_deref().map(|n| {
                        let site = Site { arena, ctx, scope: parent };
                        (n, self.handler_type(site, *inner, arm, depth).unwrap_or(self.types.error))
                    });
                    r.join(self.arm_rank_depth(arena, ctx, &arm.body, (bind, None), depth, scope), true)
                });
                if parent.optional { rank } else { rank.float_or_fixed() }
            }
            Expr::IfExpr { .. } | Expr::MatchExpr { .. } | Expr::Trust { .. } => {
                self.flow_rank(arena, ctx, Tail::Expr(expr), depth, scope)
            }
            Expr::Call { .. } if depth != 0 && let Some(scope) = scope => {
                self.call_rank(Site { arena, ctx, scope }, expr, depth)
            }
            Expr::Cast { .. } | Expr::Ident(_) | Expr::Field { .. } | Expr::Index { checked: false, .. } => {
                if depth != 0 && let Some(scope) = scope
                    && let Some(ty) = self.local_type(Site { arena, ctx, scope }, id, depth)
                {
                    return self.value_rank(ty);
                }
                match self.lookup_untyped_const(arena, ctx, id) {
                    Some((_, _, UntypedConst::Float)) => Rank::Float,
                    Some((_, _, UntypedConst::Int(e))) if e.neg => Rank::Negative,
                    Some(_) => Rank::Positive,
                    None => Rank::Fixed,
                }
            }
            _ => Rank::Fixed,
        }
    }

    // Statement and expression tails share control flow and binding rules.
    fn flow_rank(
        &self, arena: &Arena, ctx: &FnCtx, tail: Tail<'_>, depth: u8, scope: Option<&Scope<'_>>,
    ) -> Rank {
        match tail {
            Tail::Expr(Expr::Trust { body, .. }) | Tail::Stmt(Stmt::Trust { body, .. }) if scope.is_some() => {
                let rank = self.arm_rank_depth(arena, ctx, body, (None, None), depth, scope);
                if scope.is_some_and(|s| s.optional) { rank } else { rank.float_or_fixed() }
            }
            Tail::Expr(Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body })
            | Tail::Stmt(Stmt::If { cond_bind, cond, then_body, elifs, else_body }) if !else_body.is_empty() => {
                let payload = |cond| scope.and_then(|scope| self.local_type(Site { arena, ctx, scope }, cond, depth))
                    .and_then(|ty| self.types.unwrap_opt(ty)).unwrap_or(self.types.error);
                let first = cond_bind.as_deref().map(|n| (n, payload(*cond)));
                let mut r = self.arm_rank_depth(arena, ctx, then_body, (first, None), depth, scope);
                for (bind, condition, body) in elifs {
                    if scope.is_none() && r == Rank::Fixed { return r; }
                    let local = (bind.as_deref().map(|n| (n, payload(*condition))), None);
                    r = r.join(self.arm_rank_depth(arena, ctx, body, local, depth, scope), scope.is_some());
                }
                if scope.is_none() && r == Rank::Fixed { return r; }
                r.join(self.arm_rank_depth(arena, ctx, else_body, (None, None), depth, scope), scope.is_some())
            }
            Tail::Expr(Expr::MatchExpr { scrut, arms })
            | Tail::Stmt(Stmt::Match { scrut, arms }) if scope.is_some() => {
                let en = scope.and_then(|scope| self.local_type(Site { arena, ctx, scope }, *scrut, depth))
                    .and_then(|ty| self.types.enum_id_of(ty))
                    .map(|(id, _)| &self.types.enums[id.0 as usize]);
                arms.iter().fold(Rank::IntExpr, |r, a| {
                    let pat = Some((&a.pat, en));
                    r.join(self.arm_rank_depth(arena, ctx, &a.body, (None, pat), depth, scope), true)
                })
            }
            _ => Rank::Fixed,
        }
    }

    fn arm_rank_depth(
        &self, arena: &Arena, ctx: &FnCtx, body: &[StmtId],
        (bind, pattern): (Option<(&str, TyId)>, Option<ArmPattern<'_>>), depth: u8, scope: Option<&Scope<'_>>,
    ) -> Rank {
        if scope.is_none() && (bind.is_some() || body.len() != 1) { return Rank::Fixed; }
        let Some((&sid, prefix)) = body.split_last() else { return Rank::Fixed };
        if scope.is_none() && depth >= 32 { return Rank::Fixed; }
        let next = if scope.is_some() { depth.max(1) } else { depth + 1 };
        // An arm that exits contributes no value to the operand.
        if scope.is_some() && self.stmts_diverge(arena, body) { return Rank::IntExpr; }
        let optional = scope.is_some_and(|s| s.optional);
        let local = Scope { parent: scope, bind, pattern, prefix, optional, bindings: scope.and_then(|s| s.bindings) };
        let nested = scope.map(|_| &local);
        match arena.get_stmt(sid).0 {
            Stmt::Expr(id) if optional || !matches!(arena.get_expr(*id).0, Expr::None | Expr::DotIdent(_)) => {
                self.rank_depth(arena, ctx, *id, next, nested)
            }
            t if scope.is_some() => self.flow_rank(arena, ctx, Tail::Stmt(t), next, nested),
            _ => Rank::Fixed,
        }
    }

    // Follow projections and aliases without instantiating a method or checking an arm.
    fn local_type(&self, site: Site<'_>, id: ExprId, depth: u8) -> Option<TyId> {
        self.lookup_type(site, id, depth, false)
    }

    fn lookup_type(&self, site: Site<'_>, id: ExprId, depth: u8, payload: bool) -> Option<TyId> {
        if depth > 32 { return None; }
        let Site { arena, ctx, .. } = site;
        match arena.get_expr(id).0 {
            Expr::Ident(n) => self.binding(site, n, depth, payload).or_else(|| ctx.lookup(n)),
            Expr::Index { base, checked: false, .. } => self.index_type(site, *base, depth),
            Expr::Field { base, name } => {
                let ty = self.local_type(site, *base, depth + 1)?;
                let field = self.types.struct_id_of(ty).and_then(|(sid, _)| {
                    let s = &self.types.structs[sid.0 as usize];
                    Some(s.fields[s.field_index(name)?].ty)
                });
                Some(field.unwrap_or(self.types.error))
            }
            Expr::Cast { ty, .. } => self.float_decl(ctx, Some(ty), payload),
            _ => None,
        }
    }

    fn index_type(&self, site: Site<'_>, base: ExprId, depth: u8) -> Option<TyId> {
        let ty = self.local_type(site, base, depth + 1)?;
        self.vec_buf_elem(ty).map(|v| v.2).or_else(|| self.types.elem_ty(ty))
    }

    // An argument or initializer keeps the bindings visible at its definition.
    fn source_type(&self, site: Site<'_>, id: ExprId, depth: u8, optional: bool) -> Option<TyId> {
        if depth > 32 { return None; }
        self.lookup_type(site, id, depth, optional).or_else(|| {
            let scope = Scope { optional, ..*site.scope };
            self.cmp_width(self.rank_depth(site.arena, site.ctx, id, depth, Some(&scope)))
        })
    }

    // Read a method declaration without instantiating its receiver.
    fn rank_method(&self, sid: Option<StructId>, eid: Option<EnumId>, name: &str) -> Option<Callee<'_>> {
        let (module, ty, origin) = if let Some(id) = sid {
            if let Some(fid) = self.method_map[id.0 as usize].get(name) {
                return Some(Callee::Typed(self.fns[fid.0 as usize].ret));
            }
            let s = &self.types.structs[id.0 as usize];
            (s.module, &s.name, &s.generic_origin)
        } else {
            if let Some(fid) = self.enum_method_map.get(&(eid?, name.to_owned())) {
                return Some(Callee::Typed(self.fns[fid.0 as usize].ret));
            }
            let e = &self.types.enums[eid?.0 as usize];
            (e.module, &e.name, &e.generic_origin)
        };
        if self.generic_methods.is_empty() { return None; }
        let (mi, owner) = origin.as_ref().map_or((module, ty), |(mi, n, _)| (*mi, n));
        self.generic_methods.get(&(mi, owner.clone(), name.to_owned())).map(Callee::Generic)
    }

    fn rank_callee(&self, site: Site<'_>, callee: ExprId, depth: u8) -> Option<Callee<'_>> {
        let Site { arena, ctx, .. } = site;
        let (mi, name) = match arena.get_expr(callee).0 {
            Expr::Ident(n) if self.binding(site, n, depth, false).is_none() && !self.is_value_ident(ctx, n) => {
                if let Some(f) = self.rank_method(ctx.recv, ctx.recv_enum, n) { return Some(f); }
                if self.has_callable(ctx.module, n) { (ctx.module, n) }
                else { (self.find_imported_mod_ro(ctx.module, n, Self::has_callable).ok()??, n) }
            }
            Expr::Field { base, name } => {
                if let Some(ty) = self.local_type(site, *base, depth) {
                    let sid = self.types.struct_id_of(ty).map(|s| s.0);
                    let eid = self.types.enum_id_of(ty).map(|e| e.0);
                    return self.rank_method(sid, eid, name);
                }
                (self.as_mod_prefix(arena, ctx, *base, name)?.0, name)
            }
            _ => return None,
        };
        if let Some(fid) = self.fn_map[mi].get(name) {
            return Some(Callee::Typed(self.fns[fid.0 as usize].ret));
        }
        self.generic_fns[mi].get(name).map(Callee::Generic)
    }

    // Read the declared result before inferring a width from supplied arguments.
    fn call_rank(&self, site: Site<'_>, expr: &Expr, depth: u8) -> Rank {
        let Expr::Call { callee, type_args, args } = expr else { return Rank::Fixed };
        let optional = site.scope.optional;
        let value = |ty| self.value_rank(if optional { self.types.unwrap_opts(ty) } else { ty });
        let f = match self.rank_callee(site, *callee, depth) {
            Some(Callee::Generic(f)) => f,
            Some(Callee::Typed(ty)) => return value(ty),
            None => return Rank::Fixed,
        };
        let Some(n) = scalar_name(f.ret.as_ref(), optional) else { return Rank::Fixed };
        let Some(slot) = f.type_params.iter().position(|p| p == n) else {
            return self.types.scalar_by_name(n).map_or(Rank::Fixed, |ty| self.value_rank(ty));
        };
        if !type_args.is_empty() {
            return self.float_decl(site.ctx, type_args.get(slot), optional).map_or(Rank::Fixed, value);
        }
        let mut evidence = Rank::IntExpr;
        for (i, arg) in args.iter().enumerate() {
            let Some(ty) = crate::check::infer::param_type(&f.params, arg, i) else { return Rank::Fixed };
            if !crate::check::mono::mentions(ty, n) { continue; }
            if !matches!(ty, TypeExpr::Named(v) if v == n) { return Rank::Fixed; }
            let Some(t) = self.source_type(site, arg.value, depth.max(1), optional) else { return Rank::Fixed };
            let r = value(t);
            if evidence != Rank::IntExpr && evidence != r { return Rank::Fixed; }
            evidence = r;
        }
        evidence
    }

    fn handler_type(&self, site: Site<'_>, inner: ExprId, arm: &CatchArm, depth: u8) -> Option<TyId> {
        if !arm.is_payload { return None; }
        let [tag] = arm.tags.as_slice() else { return None };
        let Expr::Call { callee, .. } = site.arena.get_expr(inner).0 else { return None };
        let Callee::Generic(f) = self.rank_callee(site, *callee, depth)? else { return None };
        let errors = f.err_set.as_ref()?;
        let (_, ty, _) = errors.payloads.iter().find(|(i, _, _)| errors.add.get(*i) == Some(tag))?;
        let TypeExpr::Named(n) = ty else { return None };
        self.types.scalar_by_name(n)
    }

    fn value_rank(&self, ty: TyId) -> Rank {
        if ty == self.types.f32_ { Rank::Narrow }
        else if ty == self.types.f64_ { Rank::Wide }
        else { Rank::Fixed }
    }
}
