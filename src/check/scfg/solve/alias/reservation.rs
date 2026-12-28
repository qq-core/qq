//! Check that a nested scalar write finishes before the outer call uses the same slot.
use super::*;
use crate::ast::StmtId;

fn scalar_body<'a>(c: &'a Checked, f: &crate::check::FnSig) -> Option<&'a [crate::ast::StmtId]> {
    if f.has_trust
        || f.has_arena_trust
        || f.fallible
        || f.declared_effects.0 | f.inferred_effects.0 != 0
        || f.defaults.iter().any(Option::is_some)
    {
        return None;
    }
    let (id, _, req, ens, body) = c.fn_bodies.get(f.id.0 as usize)?;
    (*id == f.id && req.is_empty() && ens.is_empty() && !body.is_empty()).then_some(body)
}

fn reservation_call(c: &Checked, sum: &Summary, call: ExprId, count: usize) -> bool {
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(call).0 else {
        return false;
    };
    if args.len() != count || !matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_))) {
        return false;
    }
    let Some(f) = call_sig(c, *callee) else {
        return false;
    };
    if f.recv.is_some()
        || f.recv_enum.is_some()
        || f.params.len() != count
        || scalar_body(c, f).is_none()
    {
        return false;
    }
    if f.params.iter().any(|p| p.2)
        || actual_args(c, call.0)
            .enumerate()
            .any(|(i, a)| a.param != Some(i) || f.params[i].1 != c.ty_of(a.expr))
    {
        return false;
    }
    let cs = call_summary(c, sum, call.0);
    split_contract(c, sum, call, *callee, cs)
        && !cs.ret_all
        && !cs.glob_all
        && !cs.is_arena
        && (cs.mut_p | cs.scalar_mut) == 2
        && (cs.close_p | cs.reset_p | cs.invoke_p | cs.close_borrow | cs.must_close | cs.glob_mut)
            == 0
}

// The inner scalar call finishes before the outer call uses its first
// operand. Only a direct parameter or the address of a scalar local is stable.
pub(super) fn stable_slot(
    c: &Checked,
    cfg: &Scfg,
    st: &State,
    sum: &Summary,
    call: ExprId,
    vals: &[AliasPlace],
) -> bool {
    let Some((effect, prior)) = vals.split_last() else {
        return false;
    };
    if effect.group != 1 || effect.expr.is_some() || !effect.mutable || prior.is_empty() {
        return false;
    }
    let key = effect.key;
    if st.saturated || key != root_only(key) || c.ty_of(call) != c.types.void {
        return false;
    }
    let arena = &c.program.arena;
    let Expr::Call { args, .. } = arena.get_expr(call).0 else {
        return false;
    };
    let [slot, scalar] = args.as_slice() else {
        return false;
    };
    if prior
        .iter()
        .any(|v| v.group != 0 || v.key != key || v.expr != Some(slot.value))
    {
        return false;
    }
    let Expr::Call { args, .. } = arena.get_expr(scalar.value).0 else {
        return false;
    };
    let [other] = args.as_slice() else {
        return false;
    };
    let ty = c.ty_of(slot.value);
    if ty != c.ty_of(other.value)
        || !matches!(c.types.get(ty),
        Ty::Ptr { inner, is_const: false } if is_scalar_ty(c, *inner))
    {
        return false;
    }
    let stable = |id| {
        let local = match *arena.get_expr(id).0 {
            Expr::AddrOf(x) if root_kind(key) == SC_ROOT_LOCAL => x,
            Expr::Ident(_) if root_kind(key) == SC_ROOT_PARAM => id,
            _ => return false,
        };
        matches!(arena.get_expr(local).0, Expr::Ident(_))
            && matches!(c.expr_res.get(&local), Some(ExprRes::Local(_)))
            && expr_key(c, cfg, local, 0) == key
    };
    stable(slot.value)
        && stable(other.value)
        && !st.deps.iter().any(|d| d.place == key)
        && (root_kind(key) != SC_ROOT_PARAM
            || copy::incoming_parameter(c, cfg, st, slot.value, key))
        && reservation_call(c, sum, call, 2)
        && reservation_call(c, sum, scalar.value, 1)
}

// A stable incoming pointer is evaluated first. The method returns
// a scalar before the outer call starts, so no second loan survives.
pub(super) fn completed_scalar(
    c: &Checked,
    cfg: &Scfg,
    st: &State,
    facts: &Facts,
    call: ExprId,
) -> bool {
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else {
        return false;
    };
    let Some(f) = call_sig(c, *callee) else {
        return false;
    };
    let [first, inner] = args.as_slice() else {
        return false;
    };
    if f.params.len() != 2
        || f.recv.is_some()
        || f.recv_enum.is_some()
        || scalar_body(c, f).is_none()
        || (!is_scalar_ty(c, f.ret) && f.ret != c.types.void)
        || args
            .iter()
            .zip(&f.params)
            .any(|(a, p)| p.2 || a.name.is_some() || p.1 != c.ty_of(a.value))
    {
        return false;
    }
    let ty = c.ty_of(first.value);
    if !matches!(c.types.get(ty), Ty::Ptr { inner, is_const: false }
        if matches!(c.types.get(*inner), Ty::Struct(_)))
        || !is_scalar_ty(c, c.ty_of(inner.value))
        || !matches!(c.expr_res.get(&first.value), Some(ExprRes::Local(_)))
    {
        return false;
    }
    let key = expr_key(c, cfg, first.value, 0);
    if !copy::incoming_parameter(c, cfg, st, first.value, key)
        || st
            .deps
            .iter()
            .any(|x| root_only(x.place) == key && x.physical())
    {
        return false;
    }
    let Expr::Call { callee, .. } = *arena.get_expr(inner.value).0 else {
        return false;
    };
    let Expr::Field { base, .. } = *arena.get_expr(callee).0 else {
        return false;
    };
    c.ty_of(base) == ty
        && matches!(arena.get_expr(base).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_)))
        && expr_key(c, cfg, base, 0) == key
        && scalar_method(c, facts, inner.value, 0, &mut 256)
}

// Check the body, including implicit helpers. Summary bits alone can
// miss a deferred action, an indirect store or a write through a view.
fn scalar_method(c: &Checked, facts: &Facts, call: ExprId, d: u8, budget: &mut usize) -> bool {
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(call).0 else {
        return false;
    };
    if d > 12
        || !matches!(
            c.expr_res.get(callee),
            Some(ExprRes::MethodCall { .. } | ExprRes::Fn(_))
        )
    {
        return false;
    }
    let Some(f) = call_sig(c, *callee) else {
        return false;
    };
    let Some(body) = scalar_body(c, f) else {
        return false;
    };
    if f.recv.is_none()
        || f.recv_enum.is_some()
        || super::super::super::summary::is_close(f)
        || f.params.len() != args.len()
        || args.len() >= 63
        || !is_scalar_ty(c, f.ret)
        || f.params.iter().any(|p| !is_scalar_ty(c, p.1))
        || !args
            .iter()
            .all(|a| read::expr(c, facts, a.value, d, budget, true))
    {
        return false;
    }
    scalar_effects(c, facts, body, d + 1, budget)
}

fn scalar_effects(
    c: &Checked,
    facts: &Facts,
    body: &[crate::ast::StmtId],
    d: u8,
    budget: &mut usize,
) -> bool {
    use crate::ast::Stmt;
    if d > 12 || body.len() > *budget {
        return false;
    }
    *budget -= body.len();
    let arena = &c.program.arena;
    for s in body {
        let id = match arena.get_stmt(*s).0 {
            Stmt::If {
                cond_bind: None,
                cond,
                then_body,
                elifs,
                else_body,
            } => {
                if !read::expr(c, facts, *cond, d, budget, true)
                    || !scalar_effects(c, facts, then_body, d + 1, budget)
                    || !scalar_effects(c, facts, else_body, d + 1, budget)
                {
                    return false;
                }
                for (bind, cond, block) in elifs {
                    if bind.is_some()
                        || !read::expr(c, facts, *cond, d, budget, true)
                        || !scalar_effects(c, facts, block, d + 1, budget)
                    {
                        return false;
                    }
                }
                continue;
            }
            stmt @ (Stmt::Assign { target, .. } | Stmt::IncDec { target, .. }) => {
                let ty = c.ty_of(*target);
                let valid = match *arena.get_expr(*target).0 {
                    Expr::Index { base, idx, .. } => {
                        is_scalar_ty(c, ty)
                            && matches!(arena.get_expr(base).0, Expr::Ident(_))
                            && matches!(c.expr_res.get(&base), Some(ExprRes::SelfField(..)))
                            && matches!(c.vec_buf_elem(c.ty_of(base)), Some((_, false, elem)) if elem == ty)
                            && read::expr(c, facts, idx, d, budget, true)
                    }
                    Expr::Ident(_) => {
                        matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                            || is_scalar_ty(c, ty)
                                && matches!(c.expr_res.get(target), Some(ExprRes::SelfField(..)))
                    }
                    _ => false,
                };
                if !valid {
                    return false;
                }
                let Stmt::Assign { value, .. } = stmt else {
                    if !is_scalar_ty(c, ty) {
                        return false;
                    }
                    continue;
                };
                let ty = c.ty_of(*value);
                if facts.moves(ty) || facts.owns(ty) {
                    return false;
                }
                if let Expr::AddrOf(e) = *arena.get_expr(*value).0 {
                    e
                } else {
                    *value
                }
            }
            Stmt::Expr(id) | Stmt::Return(Some(id)) => *id,
            _ => return false,
        };
        if matches!(*arena.get_expr(id).0, Expr::Call { callee, .. }
            if implicit_receiver(c, callee))
        {
            if !scalar_method(c, facts, id, d + 1, budget) {
                return false;
            }
        } else if !read::expr(c, facts, id, d, budget, true) {
            return false;
        }
    }
    true
}

// The left slot is fixed before the right side runs. Only accept writes to
// other inline fields of the same record, including inside direct helpers.
pub(super) fn scalar_store(
    c: &Checked,
    cfg: &Scfg,
    st: &State,
    p: &ScfgPlace,
    root: u64,
    mut rhs: ExprId,
) -> bool {
    if st.saturated
        || p.root_kind != SC_ROOT_PARAM
        || p.projection_len != 1
        || st
            .deps
            .iter()
            .any(|d| d.physical() && root_only(d.place) == root)
    {
        return false;
    }
    let Some(pr) = cfg.projections.get(p.projection_start as usize) else {
        return false;
    };
    if pr.kind != SC_PROJ_FIELD || pr.origin_expr == SC_NO {
        return false;
    }
    let field = ExprId(pr.origin_expr);
    let arena = &c.program.arena;
    let Expr::Field { base, .. } = *arena.get_expr(field).0 else {
        return false;
    };
    let ty = c.ty_of(base);
    if !matches!(c.expr_res.get(&field), Some(ExprRes::FieldAccess(_, i)) if *i as u32 == pr.value)
        || !is_scalar_ty(c, c.ty_of(field))
        || !is_scalar_ty(c, c.ty_of(rhs))
        || !matches!(c.types.get(ty), Ty::Ptr { inner, is_const: false }
            if matches!(c.types.get(*inner), Ty::Struct(_)))
        || !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_)))
        || expr_key(c, cfg, base, 0) != root
        || !copy::incoming_parameter(c, cfg, st, base, root)
    {
        return false;
    }
    let literal = |id| matches!(arena.get_expr(id).0, Expr::Int(_));
    for _ in 0..12 {
        match arena.get_expr(rhs).0 {
            Expr::Binary { lhs, rhs: next, .. } if literal(*lhs) => rhs = *next,
            Expr::Binary { lhs, rhs: next, .. } if literal(*next) => rhs = *lhs,
            Expr::Call { args, .. } => {
                let Some(first) = args.first() else {
                    return false;
                };
                if c.ty_of(first.value) != ty || expr_key(c, cfg, first.value, 0) != root {
                    return false;
                }
                return ScalarStore {
                    c,
                    ty,
                    field: pr.value,
                    fuel: 256,
                }
                .value(rhs, 0);
            }
            _ => return false,
        }
    }
    false
}

struct ScalarStore<'a> {
    c: &'a Checked,
    ty: crate::types::TyId,
    field: u32,
    fuel: usize,
}

mod fields;

impl ScalarStore<'_> {
    fn branch(
        &mut self,
        cond: ExprId,
        yes: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
        no: &[StmtId],
        d: u8,
    ) -> bool {
        self.value(cond, d)
            && self.block(yes, d + 1)
            && self.block(no, d + 1)
            && elifs.iter().all(|(bind, test, arm)| {
                bind.is_none() && self.value(*test, d) && self.block(arm, d + 1)
            })
    }

    fn owner(&self, id: ExprId) -> bool {
        self.c.ty_of(id) == self.ty
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(_)))
            && matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
    }

    fn target(&self, id: ExprId) -> bool {
        let c = self.c;
        if !is_scalar_ty(c, c.ty_of(id)) {
            return false;
        }
        match *c.program.arena.get_expr(id).0 {
            Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
            Expr::Field { base, .. } => {
                self.owner(base)
                    && matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(_, i)) if *i as u32 != self.field)
            }
            _ => false,
        }
    }

    fn block(&mut self, body: &[StmtId], d: u8) -> bool {
        use crate::ast::Stmt;
        if d > 24 || body.len() > self.fuel {
            return false;
        }
        self.fuel -= body.len();
        let c = self.c;
        body.iter().all(|s| match c.program.arena.get_stmt(*s).0 {
            Stmt::If {
                cond_bind: None,
                cond,
                then_body,
                elifs,
                else_body,
            } => self.branch(*cond, then_body, elifs, else_body, d),
            Stmt::Assign { target, value, .. } => self.target(*target) && self.value(*value, d),
            Stmt::IncDec { target, .. } => self.target(*target),
            Stmt::Expr(v) | Stmt::Return(Some(v)) => self.value(*v, d),
            _ => false,
        })
    }

    fn value(&mut self, id: ExprId, d: u8) -> bool {
        let c = self.c;
        if d > 24 || self.fuel == 0 {
            return false;
        }
        self.fuel -= 1;
        if !is_scalar_ty(c, c.ty_of(id)) { return fields::set_literal(self, id, d); }
        let n = d + 1;
        match c.program.arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) => true,
            Expr::Ident(_) => matches!(
                c.expr_res.get(&id),
                Some(ExprRes::Local(_) | ExprRes::Const(_) | ExprRes::FloatConst(_))
            ),
            Expr::Binary { lhs, rhs, .. } => self.value(*lhs, n) && self.value(*rhs, n),
            Expr::Cast { inner, .. } | Expr::Unary { inner, .. } => self.value(*inner, n),
            Expr::Field { .. } => fields::read(self, id, d),
            Expr::IfExpr {
                cond_bind: None,
                cond,
                then_body,
                elifs,
                else_body,
            } => self.branch(*cond, then_body, elifs, else_body, n),
            Expr::Call { args, .. } => {
                let resolved = super::super::super::summary::resolved_call(c, id.0);
                if matches!(resolved, Some(ExprRes::Builtin(Builtin::AlignUp))) {
                    return args.len() == 2 && args.iter().all(|a| self.value(a.value, n));
                }
                let Some(ExprRes::Fn(fid)) = resolved else {
                    return false;
                };
                let Some(f) = c.fns.get(fid.0 as usize) else {
                    return false;
                };
                if f.recv.is_some()
                    || f.recv_enum.is_some()
                    || args.len() != f.params.len()
                    || args.len() >= 63
                    || !is_scalar_ty(c, f.ret)
                {
                    return false;
                }
                let Some(body) = scalar_body(c, f) else {
                    return false;
                };
                args.iter().zip(&f.params).enumerate().all(|(i, (a, p))| {
                    a.name.is_none()
                        && !p.2
                        && c.ty_of(a.value) == p.1
                        && (i == 0 && self.owner(a.value) || self.value(a.value, n))
                }) && self.block(body, n)
            }
            _ => false,
        }
    }
}
