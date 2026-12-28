//! Check that an explicit receiver stays valid while a scalar argument is evaluated.
use super::*;
use crate::check::scfg::summary::FnSummary;

const SELF_KEY: u64 = (SC_ROOT_PARAM as u64) << 56;

impl ScalarStore<'_> {
    pub(super) fn owner(&self, id: ExprId) -> bool {
        self.c.ty_of(id) == self.ty
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(name))
                if self.receiver.is_none_or(|receiver| name != "self" || id == receiver))
            && matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
    }

    pub(super) fn in_helper(&mut self, check: impl FnOnce(&mut Self) -> bool) -> bool {
        // A free helper can declare its own local named `self`.
        let receiver = self.receiver.take();
        let valid = check(self);
        self.receiver = receiver;
        valid
    }
}

fn receiver_ty(c: &Checked, cfg: &Scfg, id: ExprId) -> Option<crate::types::TyId> {
    if !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&id), Some(ExprRes::Local(name)) if name == "self")
        || expr_key(c, cfg, id, 0) != SELF_KEY
    { return None; }
    let ty = c.ty_of(id);
    let Ty::Ptr { inner, is_const: false } = *c.types.get(ty) else { return None };
    let Ty::Struct(sid) = *c.types.get(inner) else { return None };
    (cfg.function(c)?.recv == Some(sid) && !c.types.structs[sid.0 as usize].packed).then_some(ty)
}

pub(in super::super) fn completed(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, cs: FnSummary,
) -> bool {
    if st.saturated || cs.ret_all || cs.glob_all || cs.is_arena
        || (cs.close_p | cs.reset_p | cs.invoke_p | cs.glob_mut | cs.must_close | cs.close_borrow) != 0
    { return false; }
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(ExprId(op.origin_expr)).0 else { return false };
    let Some(f) = call_sig(c, *callee) else { return false };
    if f.fallible || f.recv_enum.is_some() || f.params.len() != args.len()
        || f.defaults.iter().any(Option::is_some)
        || args.iter().zip(&f.params).any(|(a, p)| a.name.is_some() || p.2 || c.ty_of(a.value) != p.1)
    { return false; }
    let (receiver, scalar) = match args.as_slice() {
        [a, b] if op.place == SC_NO && f.recv.is_none() => (a.value, b.value),
        [a] if op.place != SC_NO && f.recv.is_some() => {
            let Some(first) = call::receiver(c, op) else { return false };
            (first, a.value)
        }
        _ => return false,
    };
    if !is_scalar_ty(c, c.ty_of(scalar)) { return false; }
    let (root, field) = match *arena.get_expr(receiver).0 {
        Expr::Field { base, .. } if op.place != SC_NO => {
            let Some(ExprRes::FieldAccess(_, field)) = c.expr_res.get(&receiver) else { return false };
            if !matches!(c.types.get(c.ty_of(receiver)), Ty::Struct(sid) if Some(*sid) == f.recv)
            { return false; }
            let Some(p) = cfg.places.get(op.place as usize) else { return false };
            if p.root_kind != SC_ROOT_PARAM || p.root != 0 || p.projection_len != 1
                || !cfg.projections.get(p.projection_start as usize)
                    .is_some_and(|pr| pr.kind == SC_PROJ_FIELD && pr.value as usize == *field)
            { return false; }
            (base, *field as u32)
        }
        Expr::Ident(_) => (receiver, SC_NO),
        _ => return false,
    };
    let Some(ty) = receiver_ty(c, cfg, root) else { return false };
    if st.is_addressed(SELF_KEY) || st.deps.iter().any(|d| d.physical() && root_only(d.place) == SELF_KEY) {
        return false;
    }
    let Expr::Call { callee, args, .. } = arena.get_expr(scalar).0 else { return false };
    let same_receiver = |id| receiver_ty(c, cfg, id) == Some(ty);
    match *arena.get_expr(*callee).0 {
        Expr::Field { base, .. } if field == SC_NO && same_receiver(base)
            && matches!(c.expr_res.get(callee), Some(ExprRes::MethodCall { .. })) =>
        {
            scalar_method(c, facts, scalar, 0, &mut 256)
        }
        _ if matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_))) => {
            let Some(a) = args.first().filter(|a| same_receiver(a.value)) else { return false };
            ScalarStore { c, ty, field, fuel: 256, receiver: Some(a.value) }.value(scalar, 0)
        }
        _ => false,
    }
}
