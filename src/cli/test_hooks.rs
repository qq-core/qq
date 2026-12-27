//! Bind trusted filesystem and clock adapters after ordinary checking.
use crate::ast::{AssignOp, Expr, ExprId, Stmt};
use crate::check::{Builtin, Checked, ExprRes, FnSig};
use crate::mir::RuntimeFn as Rt;
use crate::span::{DiagBag, SourceMap, Span};
use crate::types::{FnId, Ty, TyId};
use std::collections::HashMap;

fn sdk(c: &Checked, sm: &SourceMap, file: &str) -> Option<usize> {
    c.program.modules.iter().position(|m| m.is_std &&
        sm.get(m.file).path.as_deref().is_some_and(|p| p.ends_with(file)))
}

fn guard(f: &FnSig, module: usize) -> bool {
    f.module == module && f.recv.is_none() && f.recv_enum.is_none() && !f.is_test
        && matches!(f.name.as_str(), "fs_guard" | "clock_guard")
}

pub(super) fn check(c: &Checked, sm: &SourceMap, diags: &mut DiagBag) {
    if diags.has_errors() { return; }
    let Some(m) = sdk(c, sm, "mock.qq") else { return };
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
            Rt::UnixMs => "_sys_unix_ms",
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
fn publish_owned(c: &mut Checked, fid: FnId, str_module: usize) {
    let f = &c.fns[fid.0 as usize];
    let [(name, ty, _)] = f.params.as_slice() else { return };
    let (ty, u, b, text) = (*ty, c.types.u64_, c.types.u8_, c.types.str_);
    if !f.is_private || f.fallible || f.ret != text || !c.is_str_buf_ty(ty) { return; }
    let Ty::Struct(sid) = *c.types.get(ty) else { return };
    let owner = &c.types.structs[sid.0 as usize];
    let [ptr, len, cap] = owner.fields.as_slice() else { return };
    if owner.module != str_module || ptr.name != "ptr" || len.name != "len" || cap.name != "cap"
        || *c.types.get(ptr.ty) != (Ty::Ptr { is_const: false, inner: b }) || len.ty != u || cap.ty != u {
        return;
    }
    let Some(body_idx) = c.fn_bodies.iter().position(|(id, _, req, ens, _)| {
        *id == fid && req.is_empty() && ens.is_empty()
    }) else { return };
    let (span, name, pt) = (f.span, name.clone(), ptr.ty);
    let obj = typed(c, Expr::Ident(name.clone()), ty, span, Some(ExprRes::Local(name)));
    let fields = [("ptr", pt), ("len", u), ("cap", u)];
    let targets = std::array::from_fn::<_, 3, _>(|i| {
        let (name, ty) = fields[i];
        typed(c, Expr::Field { base: obj, name: name.into() }, ty, span, Some(ExprRes::FieldAccess(sid, i)))
    });
    let mut body = Vec::with_capacity(6);
    let [ptr, len] = [("$raw_ptr", pt), ("$raw_len", u)].map(|(name, ty)| {
        let source = if ty == pt { targets[0] } else { targets[1] };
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

pub(super) fn install(c: &mut Checked, sm: &SourceMap, filter: &str) -> Option<FnId> {
    let m = sdk(c, sm, "mock.qq")?;
    let h = sdk(c, sm, "_mock_hooks.qq")?;
    let live = c.test_fns(filter);
    if !c.fns.iter().any(|f| live[f.id.0 as usize] && guard(f, m)) { return None; }
    let adapters: HashMap<_, _> = c.fns.iter().filter(|f| f.module == h && f.recv.is_none()
        && f.recv_enum.is_none() && !f.is_test).map(|f| (f.name.as_str(), f.id)).collect();
    let thread = *adapters.get("_thread")?;
    let (ready, yes) = (*adapters.get("_ready")?, *adapters.get("_yes")?);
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
    if let (Some(fid), Some(str_module)) = (publish, sdk(c, sm, "str.qq")) {
        publish_owned(c, fid, str_module);
    }
    Some(thread)
}
