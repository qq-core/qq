//! Bind trusted filesystem and clock adapters after ordinary checking.
use crate::ast::{AssignOp, Expr, ExprId, SdkAdapter, Stmt};
use crate::check::{Builtin, Checked, ExprRes, FnSig};
use crate::mir::RuntimeFn as Rt;
use crate::span::{DiagBag, Span};
use crate::types::{FnId, Intrinsic, Ty, TyId};
use std::collections::HashMap;

fn sdk(c: &Checked, adapter: SdkAdapter) -> Option<usize> {
    c.program.modules.iter().position(|m| m.sdk_adapter == Some(adapter))
}

fn guard(f: &FnSig, module: usize) -> bool {
    f.module == module && f.recv.is_none() && f.recv_enum.is_none() && !f.is_test
        && matches!(f.name.as_str(), "fs_guard" | "clock_guard")
}

pub(super) fn check(c: &Checked, diags: &mut DiagBag) {
    if diags.has_errors() { return; }
    let Some(m) = sdk(c, SdkAdapter::Mock) else { return };
    let mut refs: Vec<_> = c.fns.iter().filter(|f| guard(f, m)).map(|f| (f.id, None)).collect();
    if refs.is_empty() { return; }
    c.production_refs(&mut refs);
    for (_, span) in refs {
        if let Some(span) = span {
            diags.error("E105", span, "mock guards are only available to tests and their private helpers");
        }
    }
}

fn builtin_target(b: Builtin, callee: &Expr, arity: usize) -> Option<&'static str> {
    Some(match b {
        Builtin::ReadDir if arity == 2 => "_raw_read_dir_fd",
        Builtin::ReadDir if arity == 1 => "_raw_read_dir",
        Builtin::RealPath => "_raw_real_path",
        Builtin::Rt(rt) => match rt {
            Rt::ClockNs => "_clock_ns",
            Rt::Reactor => "_sys_reactor",
            Rt::UnixMs => "_sys_unix_ms",
            Rt::ClockMs => "_sys_clock_ms",
            Rt::SleepNs => "_sleep_ns",
            Rt::OpenFd => "fd_open",
            Rt::CloseFd => "fd_close",
            Rt::ReadFd => "_raw_read_fd",
            Rt::WriteFd => "_raw_write_fd",
            Rt::PreadFd => "_raw_pread_fd",
            Rt::PwriteFd => "_raw_pwrite_fd",
            Rt::FileSize => "fd_size",
            Rt::FileSync => "fd_sync",
            Rt::SeekFd => "fd_seek",
            Rt::TruncateFd => "fd_truncate",
            Rt::PathKind => "_raw_get_path_kind",
            Rt::FileExists => "_raw_get_exists",
            Rt::RemoveFile => "_raw_remove",
            Rt::Mkdir => "_raw_mkdir",
            Rt::Rename => "_raw_rename",
            Rt::RemoveDir => "_raw_rmdir",
            Rt::ChmodExec => "_raw_chmod",
            Rt::FsAt => "_raw_fs_at",
            Rt::Stat if matches!(callee, Expr::Ident(name) if name == "file_stat") => "_raw_stat_fd",
            Rt::Stat => "_raw_stat_path",
            _ => return None,
        },
        _ => return None,
    })
}

fn typed(c: &mut Checked, expr: Expr, ty: TyId, span: Span, res: Option<ExprRes>) -> ExprId {
    let id = c.program.arena.expr(expr, span);
    c.expr_ty.insert(id, ty);
    if let Some(res) = res { c.expr_res.insert(id, res); }
    id
}

// The raw result takes ownership of the detached SDK buffer allocation.
fn publish_owned(c: &mut Checked, fid: FnId) {
    let f = &c.fns[fid.0 as usize];
    let [(name, ty, _)] = f.params.as_slice() else { return };
    let (ty, u, b, text) = (*ty, c.types.u64_, c.types.u8_, c.types.str_);
    if !f.is_private || f.fallible || f.ret != text || !c.is_str_buf_ty(ty) { return; }
    let Ty::Struct(sid) = *c.types.get(ty) else { return };
    let owner = &c.types.structs[sid.0 as usize];
    let [ptr, len, cap] = owner.fields.as_slice() else { return };
    if c.program.modules[owner.module].sdk_adapter != Some(SdkAdapter::Str) || cap.name != "cap"
        || *c.types.get(ptr.ty) != (Ty::Ptr { is_const: false, inner: b }) || len.ty != u || cap.ty != u {
        return;
    }
    let Some(body_idx) = c.fn_bodies.iter().position(|(id, _, req, ens, _)| {
        *id == fid && req.is_empty() && ens.is_empty()
    }) else { return };
    let (span, name, pt) = (f.span, name.clone(), ptr.ty);
    let fields = [0, 1, 2].map(|i| {
        let field = &owner.fields[i];
        (i, field.name.clone(), field.ty)
    });
    let obj = typed(c, Expr::Ident(name.clone()), ty, span, Some(ExprRes::Local(name)));
    let targets = fields.map(|(i, name, ty)| {
        typed(c, Expr::Field { base: obj, name }, ty, span, Some(ExprRes::FieldAccess(sid, i)))
    });
    let mut body = Vec::with_capacity(6);
    let [ptr, len] = [("$raw_ptr", pt, targets[0]), ("$raw_len", u, targets[1])].map(|(name, ty, source)| {
        let decl = Stmt::DeclVar { name: name.into(), ty: None, value: Some(source) };
        let st = c.program.arena.stmt(decl, span);
        c.stmt_var_ty.insert(st, ty);
        body.push(st);
        typed(c, Expr::Ident(name.into()), ty, span, Some(ExprRes::Local(name.into())))
    });
    let null = typed(c, Expr::Int(0), pt, span, None);
    let zero = typed(c, Expr::Int(0), u, span, None);
    for (target, value) in targets.into_iter().zip([null, zero, zero]) {
        body.push(c.program.arena.stmt(Stmt::Assign { target, op: AssignOp::Set, value }, span));
    }
    let result = typed(c, Expr::Slice { base: ptr, start: None, end: Some(len) }, text, span, None);
    body.push(c.program.arena.stmt(Stmt::Return(Some(result)), span));
    c.fn_bodies[body_idx].4 = body;
}

pub(super) fn install(c: &mut Checked, filter: &str) {
    let Some(m) = sdk(c, SdkAdapter::Mock) else { return };
    let Some(h) = sdk(c, SdkAdapter::MockHooks) else { return };
    let live = c.test_fns(filter);
    if !c.fns.iter().any(|f| live[f.id.0 as usize] && guard(f, m)) { return; }
    let adapters: HashMap<_, _> = c.fns.iter().filter(|f| f.module == h && f.recv.is_none()
        && f.recv_enum.is_none() && !f.is_test).map(|f| (f.name.as_str(), f.id)).collect();
    let key_fn = |name: &str, ret| {
        let &id = adapters.get(name)?;
        let f = &c.fns[id.0 as usize];
        (f.is_private && !f.is_mono && !f.fallible && f.params.is_empty()
            && f.ret == ret && f.intrinsic.is_none()).then_some(id)
    };
    let Some(thread) = key_fn("_thread", c.types.u64_) else { return };
    let Some(ready) = key_fn("_ready", c.types.bool_) else { return };
    let Some(yes) = key_fn("_yes", c.types.bool_) else { return };
    let publish = adapters.get("_publish_owned").copied();
    let arena = &c.program.arena;
    for (&id, result) in &mut c.expr_res {
        let (expr, span) = arena.get_expr(id);
        if span.file == c.program.modules[h].file {
            // Adapters call the original SDK operations when no guard is active.
            if matches!(result, ExprRes::Fn(fid) if *fid == ready) { *result = ExprRes::Fn(yes); }
            continue;
        }
        if let ExprRes::Builtin(b) = result
            && let Expr::Call { callee, args, .. } = expr
            && let Some(target) = builtin_target(*b, arena.get_expr(*callee).0, args.len())
            && let Some(&fid) = adapters.get(target)
        {
            *result = ExprRes::Fn(fid);
        }
    }
    c.fns[thread.0 as usize].intrinsic = Some(Intrinsic::TestThread);
    if let Some(fid) = publish { publish_owned(c, fid); }
}
