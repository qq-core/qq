use crate::ast::SdkAdapter;
use crate::check::{Checked, FnSig};
use crate::mir::{DarwinLoaderOp, StdProc, WinChildOp};
use crate::types::{Effects, Ty, TyId};

fn is_mut_u64(c: &Checked, ty: TyId) -> bool {
    matches!(*c.types.get(ty), Ty::Ptr { is_const: false, inner } if inner == c.types.u64_)
}

fn has_no_contract(c: &Checked, sig: &FnSig) -> bool {
    c.fn_bodies.get(sig.id.0 as usize)
        .is_some_and(|(id, _, reqs, ens, _)| *id == sig.id && reqs.is_empty() && ens.is_empty())
}

pub(super) fn classify(c: &Checked, sig: &FnSig) -> Option<StdProc> {
    if sig.recv.is_some() || sig.recv_enum.is_some() || sig.fallible { return None; }
    let module = &c.program.modules[sig.module];
    if module.sdk_adapter == Some(SdkAdapter::DarwinLoader) {
        return darwin_loader_kind(c, sig);
    }
    match sig.name.as_str() {
        "verify" if module.sdk_adapter == Some(SdkAdapter::DarwinPolicy) => {
            let [(_, chain, _), (_, host, _)] = sig.params.as_slice() else { return None };
            let Ty::Slice { inner, is_const: true } = *c.types.get(*chain) else { return None };
            (inner == c.types.str_ && *host == inner && sig.ret == c.types.bool_ && !sig.is_private
                && sig.declared_effects == Effects::IO.union(Effects::ALLOC) && has_no_contract(c, sig))
                .then_some(StdProc::DarwinPolicy)
        }
        "_capture_proc" | "_run_proc_stderr" if module.is_std
            && (module.name == "os" || module.name == "std_os" || module.name.starts_with("std_os_")) => {
            let [(_, ptrs, _), (_, lens, _), (_, n, _), rest @ ..] = sig.params.as_slice() else { return None };
            let t = &c.types;
            if sig.ret != t.i64_ || *n != t.u64_ || !is_mut_u64(c, *ptrs) { return None; }
            match (sig.name.as_str(), rest) {
                ("_run_proc_stderr", []) if ptrs == lens && sig.declared_effects == Effects::IO.union(Effects::MEM)
                    && has_no_contract(c, sig) => Some(StdProc::RunStderr),
                ("_capture_proc", [(_, max, _), (_, out, _)]) if *max == t.u64_ && is_mut_u64(c, *lens) => {
                    let Ty::Ptr { is_const: false, inner } = *t.get(*out) else { return None };
                    (*t.get(inner) == Ty::Array { inner: t.u64_, len: 5 }).then_some(StdProc::Capture)
                }
                _ => None,
            }
        }
        _ if module.sdk_adapter == Some(SdkAdapter::WinChild) => {
            win_child_kind(c, sig).map(StdProc::WinChild)
        }
        _ => None,
    }
}

fn darwin_loader_kind(c: &Checked, sig: &FnSig) -> Option<StdProc> {
    if !sig.is_private || sig.declared_effects != Effects::IO.union(Effects::MEM) || !has_no_contract(c, sig) {
        return None;
    }
    let t = &c.types;
    let ptr = |ty, is_const| *t.get(ty) == Ty::Ptr { is_const, inner: t.u8_ };
    match (sig.name.as_str(), sig.params.as_slice()) {
        ("_open", [(_, path, _), (_, mode, _)])
            if ptr(*path, true) && *mode == t.i32_ && ptr(sig.ret, false) => Some(DarwinLoaderOp::Open),
        ("_lookup", [(_, h, _), (_, name, _)])
            if ptr(*h, false) && ptr(*name, true) && *h == sig.ret => Some(DarwinLoaderOp::Lookup),
        ("_close", [(_, h, _)]) if ptr(*h, false) && sig.ret == t.i32_ => Some(DarwinLoaderOp::Close),
        _ => None,
    }.map(StdProc::DarwinLoader)
}

fn win_child_kind(c: &Checked, sig: &FnSig) -> Option<WinChildOp> {
    let effects = match sig.name.as_str() {
        "_spawn" | "_spawn_aux" => Effects::IO.union(Effects::ALLOC).union(Effects::MEM),
        "_wait" => Effects::IO.union(Effects::SYNC),
        "_terminate" | "_close" => Effects::IO,
        _ => return None,
    };
    if sig.declared_effects != effects || !has_no_contract(c, sig) { return None; }
    let t = &c.types;
    let ptr = |ty, is_const, inner| *t.get(ty) == Ty::Ptr { is_const, inner };
    match (sig.name.as_str(), sig.params.as_slice()) {
        ("_spawn" | "_spawn_aux", [(_, p, _), (_, l, _), (_, n, _), (_, out, _)])
            if sig.ret == t.i64_ && ptr(*p, true, t.u64_) && p == l && *n == t.u64_
                && matches!(*t.get(*out), Ty::Ptr { is_const: false, inner }
                    if *t.get(inner) == Ty::Array { inner: t.u64_, len: 4 }) =>
                Some(if sig.name == "_spawn" { WinChildOp::Spawn } else { WinChildOp::SpawnAux }),
        ("_wait", [(_, p, _), (_, ms, _), (_, out, _)])
            if sig.ret == t.i64_ && *p == t.u64_ && p == ms && ptr(*out, false, t.u32_) => Some(WinChildOp::Wait),
        ("_terminate", [(_, p, _), (_, code, _)])
            if sig.ret == t.i64_ && *p == t.u64_ && *code == t.u32_ => Some(WinChildOp::Terminate),
        ("_close", [(_, p, _)]) if sig.ret == t.void && *p == t.u64_ => Some(WinChildOp::Close),
        _ => None,
    }
}
