use super::{Checked, Expr, ExprId, ExprRes, Facts, Ty, is_scalar_ty, read};
use crate::ast::{AssignOp, Stmt};
use crate::check::{FnSig, scfg::{args::actual_args, summary::is_close}};

// Match only a receiver or a formal used as a plain identifier.
fn forwarded_input(c: &Checked, from: &FnSig, id: ExprId) -> Option<Option<usize>> {
    if !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_)) {
        return None;
    }
    let Some(ExprRes::Local(name)) = c.expr_res.get(&id) else {
        return None;
    };
    if name == "self" && from.recv.is_some() {
        return Some(None);
    }
    from.params.iter().position(|(n, ty, _)| n == name && *ty == c.ty_of(id)).map(Some)
}

fn forwarded_record_slot(c: &Checked, from: &FnSig, pi: Option<usize>, call: ExprId) -> Option<Option<usize>> {
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else { return None };
    let (fid, receiver) = match c.expr_res.get(callee)? {
        ExprRes::Fn(fid) => (*fid, None),
        ExprRes::MethodCall { func, recv } => (*func, Some(*recv)),
        _ => return None,
    };
    let to = c.fns.get(fid.0 as usize)?;
    if to.params.len() != args.len() || to.recv_enum.is_some() || is_close(to) {
        return None;
    }
    let mut dest = if let Some(sid) = to.recv {
        if let Some(recv) = receiver {
            if !matches!(*arena.get_expr(*callee).0, Expr::Field { base, .. } if base == recv)
                || forwarded_input(c, from, recv)? != pi
            {
                return None;
            }
        } else if !matches!(arena.get_expr(*callee).0, Expr::Ident(_))
            || pi.is_some() || from.recv != Some(sid)
        {
            return None;
        }
        Some(None)
    } else if receiver.is_none() {
        None
    } else {
        return None;
    };
    for arg in actual_args(c, call.0) {
        let i = arg.param?;
        if c.ty_of(arg.expr) != to.params.get(i)?.1 {
            return None;
        }
        if forwarded_input(c, from, arg.expr)? == pi {
            if dest.is_some() {
                return None;
            }
            dest = Some(Some(i));
        }
    }
    dest
}

// A direct slot replacement does not write through the previous value.
pub(in super::super) fn record_store(c: &Checked, facts: &Facts, call: ExprId, pi: Option<usize>) -> bool {
    store_at(c, facts, call, pi, 0)
}

fn store_at(c: &Checked, facts: &Facts, call: ExprId, pi: Option<usize>, depth: u8) -> bool {
    if depth >= 8 {
        return false;
    }
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else { return false };
    // Unqualified methods can resolve directly to a function id.
    let Some(ExprRes::Fn(fid) | ExprRes::MethodCall { func: fid, .. }) = c.expr_res.get(callee)
        else { return false };
    let Some(sig) = c.fns.get(fid.0 as usize) else { return false };
    if sig.recv.is_some() == pi.is_some() || sig.recv_enum.is_some() || sig.has_trust || sig.has_arena_trust
        || sig.params.iter().any(|(_, t, used)| *used || facts.owns(*t) || facts.moves(*t)) { return false; }
    if sig.fallible || sig.declared_effects.0 | sig.inferred_effects.0 != 0 || sig.params.len() != args.len()
        || sig.defaults.iter().any(Option::is_some) { return false; }
    let Some((id, _, req, ens, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    if id != fid || !req.is_empty() || !ens.is_empty() || !(1..=2).contains(&body.len()) { return false; }
    let mut budget = 384;
    let first = arena.get_stmt(body[0]).0;
    if let Stmt::Expr(next) | Stmt::Return(Some(next)) = *first {
        if sig.ret != c.types.void && !is_scalar_ty(c, sig.ret) {
            return false;
        }
        if let Some(&tail) = body.get(1) {
            if !matches!(first, Stmt::Expr(_)) || !is_scalar_ty(c, sig.ret) {
                return false;
            }
            let (Stmt::Expr(out) | Stmt::Return(Some(out))) = *arena.get_stmt(tail).0 else {
                return false;
            };
            if !is_scalar_ty(c, c.ty_of(out)) || !read::expr(c, facts, out, 0, &mut budget, true) {
                return false;
            }
        }
        return forwarded_record_slot(c, sig, pi, next)
            .is_some_and(|param| store_at(c, facts, next, param, depth + 1));
    }
    let Stmt::Assign { target, value, op: AssignOp::Set } = *first else { return false };
    let load = matches!(*arena.get_expr(value).0, Expr::Deref(src)
        if matches!(c.expr_res.get(&src), Some(ExprRes::Local(_))));
    let scalar = is_scalar_ty(c, c.ty_of(target)) && (load || read::expr(c, facts, value, 0, &mut budget, true));
    if body.len() == 2 {
        if !scalar || !is_scalar_ty(c, sig.ret) { return false; }
        let (Stmt::Expr(out) | Stmt::Return(Some(out))) = *arena.get_stmt(body[1]).0 else { return false };
        if !is_scalar_ty(c, c.ty_of(out)) || !read::expr(c, facts, out, 0, &mut budget, true) { return false; }
    } else if sig.ret != c.types.void { return false; }
    // Copying a shared scalar slice from a formal only replaces its descriptor.
    let ty = c.ty_of(target);
    let slot = scalar || matches!(c.types.get(ty), Ty::Slice { inner, is_const: true } if is_scalar_ty(c, *inner))
        && c.ty_of(value) == ty && matches!(arena.get_expr(value).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&value), Some(ExprRes::Local(n))
            if sig.params.iter().any(|(name, t, _)| name == n && *t == ty));
    if pi.is_none() {
        return slot && match c.expr_res.get(&target) {
            Some(ExprRes::SelfField(..)) => true,
            Some(ExprRes::FieldAccess(..)) => matches!(*arena.get_expr(target).0, Expr::Field { base, .. }
                if matches!(c.expr_res.get(&base), Some(ExprRes::Local(n)) if n == "self")),
            _ => false,
        };
    }
    let Some((name, ty, _)) = pi.and_then(|i| sig.params.get(i)) else { return false };
    let Ty::Ptr { inner, is_const: false } = c.types.get(*ty) else { return false };
    if !matches!(c.types.get(*inner), Ty::Struct(_)) { return false; }
    let base = match *arena.get_expr(target).0 {
        Expr::Field { base, .. } if slot && matches!(c.expr_res.get(&target), Some(ExprRes::FieldAccess(..))) => base,
        Expr::Deref(base) if load && !facts.owns(*inner) && !facts.moves(*inner) && c.ty_of(value) == *inner => base,
        _ => return false,
    };
    c.ty_of(base) == *ty && matches!(c.expr_res.get(&base), Some(ExprRes::Local(n)) if n == name)
}
