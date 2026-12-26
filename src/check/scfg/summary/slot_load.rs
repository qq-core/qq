//! Ownership transfer through the SDK's raw slot loads.
use super::{FnSummary, Summary, call_summary_in};
use crate::ast::{AssignOp, BinOp, CallArg, Expr, ExprId, Stmt};
use crate::check::Builtin;
use crate::check::{Checked, ExprRes, FnSig, safety_cache::std_clone_payload, safety_util::{is_send_ty, std_short_name}};
use crate::types::{StructId, Ty, TyId};

pub(crate) fn call_summary(c: &Checked, sum: &Summary, eid: u32) -> FnSummary {
    call_summary_in(c, sum, eid, None)
}

pub(super) fn independent(c: &Checked, caller: Option<&FnSig>, eid: u32, args: &[CallArg]) -> bool {
    c.expr_ty.get(&ExprId(eid)).is_some_and(|&ty| ty != c.types.error
        && (!crate::check::safety_util::is_escape_ty(&c.types, ty, &mut Vec::new())
            || caller.is_some_and(|sig| matches!(args, [arg] if owned(c, sig, arg.value, ty)))))
}

fn uninit_payload(c: &Checked, sig: &FnSig, ty: TyId) -> Option<StructId> {
    let sid = sig.recv?;
    let (types, modules) = (&c.types, &c.program.modules);
    let record = &types.structs[sid.0 as usize];
    (sig.params.is_empty() && record.module == sig.module
        && super::super::is_uninit_struct(types, modules, sid)
        && record.generic_origin.as_ref().is_some_and(|(_, _, args)| args.as_slice() == [ty])).then_some(sid)
}

fn vec_transfer_payload(c: &Checked, sig: &FnSig) -> Option<TyId> {
    let record = &c.types.structs[sig.recv?.0 as usize];
    let (module, name, args) = record.generic_origin.as_ref()?;
    let [elem] = args.as_slice() else { return None };
    if *module != sig.module || record.module != sig.module || name != "Vec"
        || std_short_name(&c.program.modules, *module) != Some("vec") {
        return None;
    }
    match sig.name.as_str() {
        "pop" if sig.params.is_empty() && matches!(c.types.get(sig.ret), Ty::Opt(t) if t == elem) => Some(*elem),
        "swap_remove" if matches!(sig.params.as_slice(), [(_, ty, _)] if *ty == c.types.u64_) && sig.ret == *elem => Some(*elem),
        _ => None,
    }
}

// A moved Send payload or an additional SDK reference owns its result.
// Keep the receiver effects and every other source in the summary.
pub(super) fn owned_slot_result(c: &Checked, sig: &FnSig, mut result: FnSummary) -> FnSummary {
    if (result.ret_b | result.ret_a) & 1 == 0 || sig.ret == c.types.error
        || sig.ret == crate::check::fx::NO_TY || sig.fallible || !sig.errs.is_empty() {
        return result;
    }
    let payload = match sig.name.as_str() {
        "take_live" if uninit_payload(c, sig, sig.ret).is_some() => Some(sig.ret),
        "pop" | "swap_remove" => vec_transfer_payload(c, sig),
        "clone" => std_clone_payload(&c.types, &c.program.modules, sig),
        _ => None,
    };
    if payload.is_some_and(|ty| ty != c.types.error && ty != crate::check::fx::NO_TY
        && is_send_ty(&c.types, &c.program.modules, ty, &mut Vec::new())) {
        result.ret_b &= !1;
        result.ret_a &= !1;
        result.ret_self_fmask = 0;
        result.ret_self_anchor = 0;
    }
    result
}

fn owned(c: &Checked, sig: &FnSig, arg: ExprId, ty: TyId) -> bool {
    if sig.ret != ty || sig.fallible || !sig.errs.is_empty() { return false; }
    let (types, modules) = (&c.types, &c.program.modules);
    let exact = match (sig.recv, sig.name.split('$').next()) {
        (Some(_), Some("take" | "_take_live_owned")) => {
            let Some(sid) = uninit_payload(c, sig, ty) else { return false; };
            let Expr::AddrOf(field) = c.program.arena.get_expr(arg).0 else { return false; };
            matches!(c.expr_res.get(field), Some(ExprRes::SelfField(s, 0)) if *s == sid)
        }
        (None, Some("_exchange")) if sig.recv_enum.is_none() => {
            let [(slot, dst, _), (_, incoming, _)] = sig.params.as_slice() else { return false; };
            std_short_name(modules, sig.module) == Some("par") && *incoming == ty
                && matches!(types.get(*dst), Ty::Ptr { inner, is_const: false } if *inner == ty)
                && matches!(c.program.arena.get_expr(arg).0, Expr::Ident(_))
                && matches!(c.expr_res.get(&arg), Some(ExprRes::Local(name)) if name == slot)
        }
        _ => false,
    };
    exact && is_send_ty(types, modules, ty, &mut Vec::new())
}

// A returned slot value survives replacement of its old container. This applies only
// inside the SDK body. Its callers still inherit the payload's backing dependencies.
pub(in crate::check::scfg) fn body_summary(
    c: &Checked, sum: &Summary, eid: u32, caller: Option<&FnSig>, trusted: bool,
) -> FnSummary {
    let mut result = call_summary_in(c, sum, eid, caller);
    if trusted && result.ret_b == 2 && let Some(sig) = caller
        && matches!(sig.name.as_str(), "swap_remove" | "replace")
        && matches!(super::resolved_call(c, eid), Some(ExprRes::Builtin(Builtin::Load)))
        && extracted(c, sig, ExprId(eid)) {
        result.ret_b = 0;
    }
    result
}

fn extracted(c: &Checked, sig: &FnSig, load: ExprId) -> bool {
    let Some(sid) = sig.recv else { return false };
    let ty = c.ty_of(load);
    if sig.ret != ty || ty == c.types.error || sig.fallible || !sig.errs.is_empty() { return false; }
    let a = &c.program.arena;
    let expr = |e| a.get_expr(e).0;
    let stmt = |s| a.get_stmt(s).0;
    let local = |e| match c.expr_res.get(&e) {
        Some(ExprRes::Local(name)) if matches!(expr(e), Expr::Ident(_)) => Some(name),
        _ => None,
    };
    let field = |e, i| matches!(c.expr_res.get(&e), Some(ExprRes::SelfField(s, n)) if *s == sid && *n == i);
    let Expr::Call { args, .. } = expr(load) else { return false };
    let [arg] = args.as_slice() else { return false };
    let slot = arg.value;
    if !matches!(c.types.get(c.ty_of(slot)), Ty::Ptr { inner, is_const: false } if *inner == ty) { return false; }
    let Some((fid, _, _, _, body)) = c.fn_bodies.get(sig.id.0 as usize) else { return false };
    let Some(&last) = body.last() else { return false };
    let Stmt::Trust { body: block, .. } = stmt(last) else { return false };
    let [.., bind, write, tail] = block.as_slice() else { return false };
    let Stmt::Assign { target, op: AssignOp::Set, value } = *stmt(*bind) else { return false };
    let Stmt::Expr(out) = *stmt(*tail) else { return false };
    if *fid != sig.id || value != load || local(out).is_none() || local(target) != local(out) { return false; }
    if sig.name == "replace" {
        if block.len() != 3 || !matches!(sig.params.as_slice(), [(_, t, _)] if *t == ty)
            || super::super::summary_ast::cell_write(c, sig) != Some((false, ty)) { return false; }
        let addr = |e| matches!(expr(e), Expr::AddrOf(f) if field(*f, 0));
        let Stmt::Expr(store) = *stmt(*write) else { return false };
        let Expr::Call { args, .. } = expr(store) else { return false };
        return matches!(super::resolved_call(c, store.0), Some(ExprRes::Builtin(Builtin::Store)))
            && matches!(args.as_slice(), [dst, _] if addr(dst.value)) && addr(slot)
            && is_send_ty(&c.types, &c.program.modules, ty, &mut Vec::new());
    }
    if block.len() != 4 || vec_transfer_payload(c, sig) != Some(ty) || local(slot).is_none() { return false; }
    let [.., dec, _] = body.as_slice() else { return false };
    let Stmt::IncDec { target: len, inc: false } = *stmt(*dec) else { return false };
    let Stmt::Assign { target: p, op: AssignOp::Set, value: init } = *stmt(block[0]) else { return false };
    let Expr::Binary { op: BinOp::Add, lhs, .. } = *expr(init) else { return false };
    let Stmt::If { then_body, elifs, else_body, cond_bind: None, .. } = stmt(*write) else { return false };
    let [replace] = then_body.as_slice() else { return false };
    let Stmt::Assign { target: dst, op: AssignOp::Set, .. } = *stmt(*replace) else { return false };
    field(len, 1) && field(lhs, 0) && local(p) == local(slot) && elifs.is_empty() && else_body.is_empty()
        && matches!(expr(dst), Expr::Deref(q) if local(*q) == local(slot))
}
