//! Ownership transfer through the SDK's raw slot loads.
use super::{FnSummary, Summary, call_summary_in};
use crate::ast::{CallArg, Expr, ExprId};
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
