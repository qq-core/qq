//! Ownership transfer through the SDK's raw slot loads.
use super::{FnSummary, Summary, call_summary_in};
use crate::ast::{AssignOp, BinOp, CallArg, Expr, ExprId, Stmt};
use crate::check::sdk_transfer::{cursor_clone_payloads, std_collection_payloads};
use crate::check::safety_util::{is_send_ty, std_short_name};
use crate::check::{Checked, ExprRes, FnSig};
use crate::types::{StructId, Ty, TyId};

pub(crate) fn call_summary(c: &Checked, sum: &Summary, eid: u32) -> FnSummary {
    call_summary_in(c, sum, eid, None)
}

pub(super) fn independent(c: &Checked, caller: Option<&FnSig>, eid: u32, args: &[CallArg]) -> bool {
    c.expr_ty.get(&ExprId(eid)).is_some_and(|&ty| ty != c.types.error
        && (!crate::check::safety_util::is_escape_ty(&c.types, ty, &mut Vec::new())
            || caller.is_some_and(|sig| matches!(args, [arg] if owned(c, sig, ExprId(eid), arg.value, ty)))))
}

fn uninit_payload(c: &Checked, sig: &FnSig, ty: TyId) -> Option<StructId> {
    let sid = sig.recv?;
    let (types, modules) = (&c.types, &c.program.modules);
    let record = &types.structs[sid.0 as usize];
    (sig.params.is_empty() && record.module == sig.module
        && super::super::is_uninit_struct(types, modules, sid)
        && record.generic_origin.as_ref().is_some_and(|(_, _, args)| args.as_slice() == [ty])).then_some(sid)
}

fn box_payload(c: &Checked, sig: &FnSig, ty: TyId) -> bool {
    let Some(sid) = sig.recv else { return false };
    let record = &c.types.structs[sid.0 as usize];
    if record.module != sig.module || std_short_name(&c.program.modules, sig.module) != Some("box")
        || !record.generic_origin.as_ref().is_some_and(|(m, n, args)|
            *m == sig.module && n == "Box" && args.as_slice() == [ty]) {
        return false;
    }
    record.fields.first().is_some_and(|field|
        matches!(c.types.get(field.ty), Ty::Ptr { inner, is_const: false } if *inner == ty))
}

// A transferred payload no longer needs its old slot. It can still carry loans.
pub(in crate::check::scfg) fn slot_payload<'a>(c: &'a Checked, sig: &'a FnSig) -> Option<&'a [TyId]> {
    if sig.ret == c.types.error || sig.ret == crate::check::fx::NO_TY || sig.fallible || !sig.errs.is_empty() {
        return None;
    }
    let value = Some(std::slice::from_ref(&sig.ret));
    match sig.name.as_str() {
        "take_live" | "take" if uninit_payload(c, sig, sig.ret).is_some() => value,
        "take" if sig.params.is_empty() && box_payload(c, sig, sig.ret) => value,
        "replace" if matches!(sig.params.as_slice(), [(_, t, _)] if *t == sig.ret)
            && box_payload(c, sig, sig.ret) => value,
        "clone" => cursor_clone_payloads(&c.types, &c.program.modules, sig)
            .or_else(|| std_collection_payloads(&c.types, &c.program.modules, sig)),
        "pop" | "remove" | "swap_remove" | "_take_slot" | "take" | "into_iter" | "next" =>
            std_collection_payloads(&c.types, &c.program.modules, sig),
        "replace" if matches!(sig.params.as_slice(), [(_, t, _)] if *t == sig.ret)
            && super::super::summary_ast::cell_write(c, sig) == Some((false, sig.ret)) => value,
        _ => None,
    }
}

// A table copy carries its payload even when the body builds it in fresh storage.
// Send rules out payload loans. Preserve all unrelated receiver effects.
pub(super) fn owned_slot_result(c: &Checked, sig: &FnSig, mut result: FnSummary) -> FnSummary {
    let source = (result.ret_b | result.ret_a) & 1 != 0;
    let payload = if source { slot_payload(c, sig) }
        else { cursor_clone_payloads(&c.types, &c.program.modules, sig) };
    let Some(args) = payload else { return result };
    if args.iter().all(|&ty| is_send_ty(&c.types, &c.program.modules, ty, &mut Vec::new())) {
        result.ret_b &= !1;
        result.ret_a &= !1;
        result.ret_self_fmask = 0;
        result.ret_self_anchor = 0;
    } else if !source { result.ret_b |= 1; }
    result
}

fn owned(c: &Checked, sig: &FnSig, load: ExprId, arg: ExprId, ty: TyId) -> bool {
    if sig.ret != ty || sig.fallible || !sig.errs.is_empty() { return false; }
    let (types, modules) = (&c.types, &c.program.modules);
    let exact = match (sig.recv, sig.name.split('$').next()) {
        (Some(sid), Some("take" | "replace")) if matches!(c.expr_res.get(&arg), Some(ExprRes::SelfField(s, 0)) if *s == sid) => {
            box_move(c, sig, sid, load, ty)
        }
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
        && matches!(sig.name.as_str(), "take" | "swap_remove" | "replace")
        && matches!(super::resolved_call(c, eid), Some(ExprRes::Builtin(b)) if b.is_load())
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
    if matches!(c.expr_res.get(&slot), Some(ExprRes::SelfField(s, 0)) if *s == sid) {
        return box_move(c, sig, sid, load, ty);
    }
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
        return matches!(super::resolved_call(c, store.0), Some(ExprRes::Builtin(b)) if b.is_store())
            && matches!(args.as_slice(), [dst, _] if addr(dst.value)) && addr(slot)
            && is_send_ty(&c.types, &c.program.modules, ty, &mut Vec::new());
    }
    if block.len() != 4 || local(slot).is_none()
        || std_collection_payloads(&c.types, &c.program.modules, sig) != Some(std::slice::from_ref(&ty)) {
        return false;
    }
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

// Share the returned ownership fact between the solver and caller summaries.
fn box_move(c: &Checked, sig: &FnSig, sid: StructId, load: ExprId, ty: TyId) -> bool {
    if !box_payload(c, sig, ty) { return false; }
    let a = &c.program.arena;
    let expr = |id| a.get_expr(id).0;
    let stmt = |id| a.get_stmt(id).0;
    let slot = |id| matches!(c.expr_res.get(&id), Some(ExprRes::SelfField(s, 0)) if *s == sid);
    let local = |id| match c.expr_res.get(&id) { Some(ExprRes::Local(name)) => Some(name), _ => None };
    let Some((fid, _, _, _, body)) = c.fn_bodies.get(sig.id.0 as usize) else { return false; };
    let Some(&last) = body.last() else { return false; };
    let Stmt::Trust { body: block, is_arena: false } = stmt(last) else { return false; };
    let [bind, steps @ .., tail] = block.as_slice() else { return false; };
    let Stmt::Assign { target, op: AssignOp::Set, value } = *stmt(*bind) else { return false; };
    let Stmt::Expr(out) = *stmt(*tail) else { return false; };
    if *fid != sig.id || value != load || local(out).is_none() || local(target) != local(out) { return false; }
    match (sig.name.as_str(), sig.params.as_slice(), steps) {
        ("replace", [(incoming, t, _)], [write]) if *t == ty => {
            matches!(*stmt(*write), Stmt::Assign { target, op: AssignOp::Set, value }
                if matches!(expr(target), Expr::Deref(p) if slot(*p)) && local(value) == Some(incoming))
        }
        ("take", [], [release, clear]) => {
            let Stmt::Expr(free) = *stmt(*release) else { return false; };
            matches!(super::resolved_call(c, free.0), Some(ExprRes::Builtin(crate::check::Builtin::Rt(crate::mir::RuntimeFn::Free))))
                && matches!(expr(free), Expr::Call { args, .. } if matches!(args.as_slice(), [arg] if slot(arg.value)))
                && matches!(*stmt(*clear), Stmt::Assign { target, op: AssignOp::Set, value }
                    if slot(target) && matches!(expr(value), Expr::Cast { inner, .. } if matches!(expr(*inner), Expr::Int(0))))
        }
        _ => false,
    }
}
