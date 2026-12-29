//! Distinguish a private string map's writable table from its retained key bytes.
use super::*;
use crate::ast::Stmt;
use crate::check::scfg::summary::resolved_call;
use crate::types::{Effects, StructId, TyId};

fn local(c: &Checked, e: ExprId, ty: TyId) -> bool {
    c.ty_of(e) == ty && matches!(c.program.arena.get_expr(e).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&e), Some(ExprRes::Local(_)))
}

fn scalar(c: &Checked, id: ExprId, ptr: TyId) -> bool {
    if !is_scalar_ty(c, c.ty_of(id)) { return false; }
    match c.program.arena.get_expr(id).0 {
        Expr::Int(_) | Expr::Bool(_) => true,
        Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
        Expr::Field { base, name } => name == "len" && local(c, *base, ptr),
        _ => false,
    }
}

// Check every statement. A helper with the same signature could replace the
// table, save its address or return an iterator.
fn insertion(c: &Checked, eid: u32, sid: StructId, ptr: TyId) -> bool {
    let Some(ExprRes::Fn(fid)) = resolved_call(c, eid) else { return false };
    let f = &c.fns[fid.0 as usize];
    if f.recv.is_some() || f.recv_enum.is_some() || f.has_trust || f.has_arena_trust || f.fallible
        || f.effective_effects().0 & !(Effects::ALLOC.0 | Effects::DIV.0) != 0
        || f.ret != c.types.void && !is_scalar_ty(c, f.ret) || f.params.len() != 2
        || f.params.iter().any(|p| p.2) || f.defaults.iter().any(Option::is_some)
        || !f.params.iter().any(|p| p.1 == ptr) || !f.params.iter().any(|p| p.1 == c.types.str_) {
        return false;
    }
    let Some((id, _, req, ens, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    if id != fid || !req.is_empty() || !ens.is_empty() { return false; }
    let arena = &c.program.arena;
    let mut wrote = false;
    for &stmt in body {
        let value = match *arena.get_stmt(stmt).0 {
            Stmt::Expr(e) | Stmt::Return(Some(e)) => e,
            Stmt::Assign { target, value, .. }
                if local(c, target, c.ty_of(target)) && is_scalar_ty(c, c.ty_of(target)) => value,
            _ => return false,
        };
        match arena.get_expr(value).0 {
            Expr::Call { callee, args, .. } => {
                let Some(ExprRes::MethodCall { func, .. }) = resolved_call(c, value.0) else { return false };
                let set = &c.fns[func.0 as usize];
                let Expr::Field { base, .. } = *arena.get_expr(*callee).0 else { return false };
                if set.recv != Some(sid) || set.module != c.types.structs[sid.0 as usize].module
                    || set.name != "set" || !local(c, base, ptr) || args.len() != 2
                    || !args.iter().all(|a| local(c, a.value, c.types.str_) || scalar(c, a.value, ptr)) {
                    return false;
                }
                wrote = true;
            }
            Expr::Binary { lhs, rhs, .. } if scalar(c, *lhs, ptr) && scalar(c, *rhs, ptr) => {}
            _ if scalar(c, value, ptr) => {}
            _ => return false,
        }
    }
    wrote
}

fn private_table(c: &Checked, cfg: &Scfg, st: &State, expr: ExprId, d: Dep, sid: StructId) -> bool {
    let key = d.target;
    let module = c.types.structs[sid.0 as usize].module;
    // Each use starts with a copy of the identifier. Only a projection or
    // the address consumed by a checked insertion can use that copy.
    let mut fresh = false;
    let mut pending = None;
    let mut found = false;
    for (i, op) in cfg.ops.iter().enumerate() {
        if root_key(cfg, op.dst) == key {
            if fresh || op.kind != SC_MOVE || op.subkind != 0 || place_key(cfg, op.dst) != key { return false; }
            let Some(ExprRes::Fn(fid)) = resolved_call(c, op.origin_expr) else { return false };
            let f = &c.fns[fid.0 as usize];
            if f.module != module || f.recv.is_some() || f.fallible || c.types.get(f.ret) != &Ty::Struct(sid)
                || !f.params.iter().all(|p| is_scalar_ty(c, p.1)) { return false; }
            fresh = true;
        } else if let Some((temp, block)) = pending && op.kind == SC_CALL {
            if op.block != block || op.subkind != 0 || op.place != SC_NO || op.target != 2
                || cfg.values.get(op.aux as usize..).and_then(|v| v.get(..2)).is_none_or(|v| !v.contains(&temp))
                || !insertion(c, op.origin_expr, sid, c.ty_of(expr)) { return false; }
            found |= i + 1 == st.current_op as usize && place_key(cfg, temp) == d.place;
            pending = None;
        } else if root_key(cfg, op.place) == key || root_key(cfg, op.src) == key {
            if !fresh { return false; }
            match op.kind {
                SC_BORROW if pending.is_none() && place_key(cfg, op.place) == key => {
                    if root_kind(root_key(cfg, op.dst)) != SC_ROOT_TEMP
                        || !matches!(c.program.arena.exprs.get(op.origin_expr as usize), Some((Expr::AddrOf(_), _))) {
                        return false;
                    }
                    pending = Some((op.dst, op.block));
                }
                SC_COPY if place_key(cfg, op.place) == key => {
                    let Some(next) = cfg.ops.get(i + 1) else { return false };
                    if next.block != op.block || next.src != op.dst || !matches!(next.kind, SC_COPY | SC_BORROW)
                        || root_key(cfg, next.place) != key { return false; }
                }
                SC_COPY if matches!(c.program.arena.exprs.get(op.origin_expr as usize),
                    Some((Expr::Field { name, .. }, _)) if matches!(name.as_str(), "len" | "reserve" | "set")) => {}
                SC_CALL if place_key(cfg, op.place) == key => {
                    let Some(ExprRes::MethodCall { func, .. }) = resolved_call(c, op.origin_expr) else { return false };
                    let f = &c.fns[func.0 as usize];
                    if f.module != module || f.recv != Some(sid)
                        || !matches!(f.name.as_str(), "reserve" | "set") { return false; }
                }
                SC_DROP => {}
                _ => return false,
            }
        }
    }
    found && pending.is_none()
}

// A loop can merge stale key dependencies into the map. Treat them as
// shared bytes here and keep the ordinary lifetime checks for every key.
pub(super) fn retained(c: &Checked, cfg: &Scfg, st: &State, expr: ExprId, d: Dep) -> bool {
    let key = d.target;
    if key != root_only(key) || cfg.failed || st.saturated || d.conditional || d.epoch || d.carried
        || d.storage.is_some() || root_kind(d.place) != SC_ROOT_TEMP || d.place != root_only(d.place) { return false; }
    let Expr::AddrOf(id) = *c.program.arena.get_expr(expr).0 else { return false };
    let Ty::Struct(sid) = *c.types.get(c.ty_of(id)) else { return false };
    let map = &c.types.structs[sid.0 as usize];
    if map.name != "StrMap" || crate::check::safety_util::std_short_name(&c.program.modules, map.module) != Some("map")
        || !local(c, id, c.ty_of(id)) || alias::expr_key(c, cfg, id, 0) != key
        || cfg.function(c).is_none_or(|f| f.has_trust || f.has_arena_trust) { return false; }
    let mut retained = false;
    for s in st.source_deps(key).filter(|s| s.physical()) {
        if s.place != key || s.kind != 0 || s.address || s.epoch || s.carried || s.storage.is_some()
            || root_kind(s.target) != SC_ROOT_PARAM { return false; }
        retained = true;
    }
    retained && private_table(c, cfg, st, expr, d, sid)
}
