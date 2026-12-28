//! A view may be acquired after the writes to its buffer. Keep that fact per store.
use super::*;
use super::super::close::stability::{stable, stable_at, stable_binding, unused};
use crate::check::scfg::summary::direct_call_id;
use crate::types::Effects;
use crate::ast::AssignOp;

const FINAL: u8 = 1;
const SUCCESS: u8 = 2;

impl crate::check::scfg::Facts {
    // A plain value carries no owners, pointers or callbacks, even in nested fields.
    pub(in crate::check) fn plain_value(&self, c: &Checked, ty: TyId, depth: u8) -> bool {
        if depth == 0 || self.moves(ty) { return false; }
        match *c.types.get(ty) {
            Ty::Str | Ty::Bool | Ty::Int { .. } | Ty::Float { .. } => true,
            Ty::Enum(id) => !c.types.enums[id.0 as usize].is_tagged,
            Ty::Struct(id) => {
                let fields = &c.types.structs[id.0 as usize].fields;
                fields.len() <= 16 && fields.iter().all(|f| self.plain_value(c, f.ty, depth - 1))
            }
            _ => false,
        }
    }
}

impl Walk<'_> {
    fn simple_storage(&self, ty: TyId) -> bool {
        self.c.vec_buf_elem(ty).is_some_and(|(_, _, elem)| self.facts.plain_value(self.c, elem, 3))
    }

    fn local(&self, id: ExprId) -> bool {
        matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(_)))
    }

    fn buffer_view(&self, id: ExprId, slot: u32) -> bool {
        let c = self.c;
        let Expr::Call { callee, args, .. } = c.program.arena.get_expr(id).0 else { return false };
        let Expr::Field { base, .. } = *c.program.arena.get_expr(*callee).0 else { return false };
        if !args.is_empty() || !self.local(base) || self.store_path(base, slot) != 0 { return false; }
        let ty = c.ty_of(base);
        let Some((sid, true, _)) = c.vec_buf_elem(ty) else { return false };
        let Some(fid) = direct_call_id(c, id.0) else { return false };
        let f = &c.fns[fid as usize];
        c.is_str_buf_ty(ty) && f.recv == Some(sid) && f.module == c.types.structs[sid.0 as usize].module
            && f.name == "as_str" && f.params.is_empty() && !f.fallible && f.ret == c.types.str_
    }

    // Only the two pointer parameters can carry mutable state across this call.
    fn simple_frame(&self, src: u32, dst: u32, body: &[StmtId]) -> bool {
        let allowed = Effects::ALLOC.union(Effects::PANIC).union(Effects::DIV);
        let f = self.sig;
        if f.recv.is_some() || f.recv_enum.is_some() || f.has_trust || f.has_arena_trust || body.len() > 64
            || !f.declared_effects.union(f.inferred_effects).diff(allowed).is_empty() { return false; }
        for (i, &(_, ty, _)) in f.params.iter().enumerate() {
            let slot = i as u32 + 1;
            if slot != src && slot != dst && !self.facts.plain_value(self.c, ty, 1) { return false; }
        }
        for &id in body {
            let ty = match *self.c.program.arena.get_stmt(id).0 {
                Stmt::Assign { target, .. } => self.c.ty_of(target),
                Stmt::DeclVar { .. } => {
                    let Some(&ty) = self.c.stmt_var_ty.get(&id) else { return false };
                    ty
                }
                Stmt::Defer(_) | Stmt::Unpack { .. } | Stmt::UseBind { .. } | Stmt::With(_) => return false,
                _ => continue,
            };
            if self.facts.moves(ty) && !self.simple_storage(ty) { return false; }
        }
        true
    }

    pub(super) fn direct_order(&self, edge: StoreEdge, dst: ExprId, src: ExprId) -> u8 {
        if edge.dst_path != 0 || edge.dst_slot == 0 || edge.src_slot == 0 || edge.dst_slot == edge.src_slot
            || edge.arena_src || self.c.ty_of(dst) != self.c.types.str_ { return 0; }
        let arena = &self.c.program.arena;
        let Expr::Deref(pointer) = *arena.get_expr(dst).0 else { return 0 };
        if !self.local(pointer) || !self.buffer_view(src, edge.src_slot) { return 0; }
        let Some((id, _, pre, post, body)) = self.c.fn_bodies.get(self.fid as usize) else { return 0 };
        if id.0 != self.fid || !pre.is_empty() || !post.is_empty() { return 0; }
        let Some(&last) = body.last() else { return 0 };
        let Stmt::Assign { target, op: AssignOp::Set, value } = *arena.get_stmt(last).0 else { return 0 };
        if target != dst || value != src || !self.simple_frame(edge.src_slot, edge.dst_slot, body)
            || !stable(self, edge.src_slot as usize) || !stable_at(self, edge.dst_slot as usize, Some(pointer)) {
            return 0;
        }
        FINAL
    }

    pub(super) fn store_order(&self, call: ExprId, parent: StoreEdge, edge: StoreEdge, dst: ExprId, src: ExprId) -> u8 {
        if edge.dst_slot == 0 || edge.src_slot == 0 || edge.dst_slot == edge.src_slot
            || edge.arena_src || !self.local(dst) || self.store_path(dst, edge.dst_slot) != 0 { return 0; }
        let c = self.c;
        let Some((id, _, pre, post, body)) = c.fn_bodies.get(self.fid as usize) else { return 0 };
        if id.0 != self.fid || !pre.is_empty() || !post.is_empty() || !self.simple_storage(c.ty_of(dst)) { return 0; }
        let Some((&last, before)) = body.split_last() else { return 0 };
        let stmt = |id| c.program.arena.get_stmt(id).0;
        let expr = |id| c.program.arena.get_expr(id).0;
        let relay = match stmt(last) {
            Stmt::If { cond, cond_bind: None, then_body, elifs, .. } =>
                *cond == call && then_body.is_empty() && elifs.is_empty(),
            Stmt::Guard { cond, .. } => *cond == call,
            _ => false,
        };
        let order = if relay {
            if parent.order != SUCCESS || !self.local(src) || self.store_path(src, edge.src_slot) != 0 { return 0; }
            FINAL
        } else {
            let at = |s| matches!(stmt(s), Stmt::Expr(e) if *e == call);
            if !self.buffer_view(src, edge.src_slot) { return 0; }
            if at(last) { FINAL }
            else if matches!(stmt(last), Stmt::Expr(e) | Stmt::Return(Some(e)) if matches!(expr(*e), Expr::Bool(true)))
                && before.last().is_some_and(|s| at(*s)) { SUCCESS }
            else { return 0; }
        };
        // An argument evaluated after the view must not call back into the owner.
        let Expr::Call { args, .. } = expr(call) else { return 0 };
        if direct_call_id(c, call.0) != Some(parent.fid) { return 0; }
        let callee = &c.fns[parent.fid as usize];
        if args.len() != callee.params.len() || callee.fallible || !callee.errs.is_empty() { return 0; }
        if parent.dst_slot == 0 {
            let Some((sid, true, _)) = c.vec_buf_elem(c.ty_of(dst)) else { return 0 };
            if callee.name.split('$').next() != Some("push") || callee.recv != Some(sid) || args.len() != 1
                || callee.module != c.types.structs[sid.0 as usize].module { return 0; }
        } else if callee.recv.is_some() || callee.recv_enum.is_some() || callee.has_trust || callee.has_arena_trust {
            return 0;
        }
        for arg in args {
            let a = arg.value;
            if a == dst || a == src { continue; }
            // A helper may also receive a stale view through a second argument.
            if self.local(a) && self.facts.plain_value(self.c, c.ty_of(a), 1) {
                if c.ty_of(a) != c.types.str_ { continue; }
                if self.sig.params.iter().enumerate().any(|(i, p)| p.1 == c.types.str_
                    && self.store_path(a, i as u32 + 1) == 0 && stable_binding(self, i + 1)) { continue; }
            }
            if let Expr::AddrOf(base) = *expr(a) && self.local(base)
                && let Some((_, false, elem)) = c.vec_buf_elem(c.ty_of(base))
                && !self.facts.escape(elem) && self.facts.plain_value(self.c, elem, 3) { continue; }
            return 0;
        }
        if !self.simple_frame(edge.src_slot, edge.dst_slot, body) || !stable(self, edge.src_slot as usize)
            || !stable_at(self, edge.dst_slot as usize, Some(dst)) { return 0; }
        order
    }
}

fn publication_call(c: &Checked, sid: StmtId) -> Option<ExprId> {
    let arena = &c.program.arena;
    let e = match *arena.get_stmt(sid).0 {
        Stmt::Expr(e) => e,
        Stmt::Assign { target, op: AssignOp::Set, value }
            if matches!(arena.get_expr(target).0, Expr::Ident(name) if name == "_") =>
        {
            value
        }
        _ => return None,
    };
    let root = match *arena.get_expr(e).0 {
        Expr::Try(inner) | Expr::Catch { inner, .. } => inner,
        _ => e,
    };
    matches!(arena.get_expr(root).0, Expr::Call { .. }).then_some(root)
}

// The caller must construct the buffer in the block that executes the publication.
fn publication_prefix<'a>(
    c: &'a Checked, body: &'a [StmtId], call: ExprId, remaining: &mut usize, depth: u8,
) -> Option<&'a [StmtId]> {
    let Some(left) = remaining.checked_sub(body.len().max(1)) else {
        *remaining = 0;
        return None;
    };
    *remaining = left;
    if let Some(i) = body.iter().position(|&sid| publication_call(c, sid) == Some(call)) {
        return Some(&body[..=i]);
    }
    let depth = depth.checked_sub(1)?;
    for &sid in body {
        if *remaining == 0 { break; }
        let limit = *remaining;
        let mut find = |child| publication_prefix(c, child, call, remaining, depth);
        let result = match c.program.arena.get_stmt(sid).0 {
            Stmt::If { then_body, elifs, else_body, .. } => find(then_body)
                .or_else(|| elifs.iter().take(limit).find_map(|(_, _, body)| find(body)))
                .or_else(|| find(else_body)),
            Stmt::While { body, .. } | Stmt::ForRange { body, .. } | Stmt::ForIter { body, .. } => find(body),
            Stmt::Match { arms, .. } => arms.iter().take(limit).find_map(|arm| find(&arm.body)),
            _ => None,
        };
        if result.is_some() { return result; }
    }
    None
}

// Require a disjoint local output for each preceding publication.
pub(in crate::check::scfg) fn fresh_buffer(
    c: &Checked, fid: u32, call: ExprId, addr: ExprId, initializes: impl Fn(ExprId) -> bool,
    earlier_output: impl Fn(ExprId, ExprId) -> bool,
) -> bool {
    use crate::check::safety_util::std_short_name;

    let Some((id, _, _, _, body)) = c.fn_bodies.get(fid as usize) else { return false };
    if id.0 != fid || body.len() > 128 { return false; }
    let expr = |e| c.program.arena.get_expr(e).0;
    let Expr::AddrOf(base) = *expr(addr) else { return false };
    let Some(ExprRes::Local(name)) = c.expr_res.get(&base) else { return false };
    let ty = c.ty_of(base);
    if !c.is_str_buf_ty(ty) || matches!(c.types.get(ty), Ty::Ptr { .. }) { return false; }
    let Some((&publish, before)) = publication_prefix(c, body, call, &mut 256, 8).and_then(<[_]>::split_last)
        else { return false };
    let same = |e| matches!(expr(e), Expr::Ident(_))
        && matches!(c.expr_res.get(&e), Some(ExprRes::Local(n)) if n == name);
    let builtin = |e| {
        let f = &c.fns[direct_call_id(c, e)? as usize];
        (std_short_name(&c.program.modules, f.module) == Some("str")).then_some(f)
    };
    // Reading a length or capacity copies an integer. Check all other uses in the statement.
    let scalar = |id| matches!(*expr(id), Expr::Field { base, .. } if same(base))
        && matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) && c.types.is_int(c.ty_of(id));
    let observation = |id| {
        if let Expr::Binary { op, lhs, rhs } = *expr(id) && op.is_cmp() {
            return match (scalar(lhs), scalar(rhs)) {
                (true, true) => Some(id),
                (true, false) => Some(lhs),
                (false, true) => Some(rhs),
                _ => None,
            };
        }
        scalar(id).then_some(id)
    };
    let mut fresh = false;
    for &sid in before {
        let stmt = c.program.arena.get_stmt(sid).0;
        let init = match *stmt {
            Stmt::Assign { target, op: AssignOp::Set, value } if same(target) => Some(value),
            Stmt::UseBind { name: ref local, value } | Stmt::DeclVar { name: ref local, value: Some(value), .. }
                if local == name => Some(value),
            _ => None,
        };
        if let Some(value) = init {
            if fresh { return false; }
            // An earlier declaration can have the same name and a distinct CFG binding.
            if !initializes(value) { continue; }
            if c.ty_of(value) != ty { return false; }
            let Expr::Call { args, .. } = expr(value) else { return false };
            let Some(f) = builtin(value.0) else { return false };
            if f.recv.is_some() || !matches!(f.name.as_str(), "buf_new" | "buf_from" | "buf_with_cap")
                || !args.iter().all(|a| matches!(expr(a.value), Expr::Str(_) | Expr::Int(_))) { return false; }
            fresh = true;
            continue;
        }
        if fresh && let Stmt::Assign { value, .. } | Stmt::DeclVar { value: Some(value), .. }
              | Stmt::If { cond: value, .. } | Stmt::Guard { cond: value, .. } = *stmt
            && let Some(read) = observation(value) {
            if !unused(c, name, sid, read) { return false; }
            continue;
        }
        if fresh && let Stmt::Expr(e) = *stmt && let Expr::Call { callee, args, .. } = expr(e)
            && let Expr::Field { base, .. } = *expr(*callee) && same(base)
            && args.len() == 1 && matches!(expr(args[0].value), Expr::Str(_))
            && builtin(e.0).is_some_and(|f| f.recv.is_some() && f.name == "push") { continue; }
        if fresh && !unused(c, name, sid, addr) {
            let prior = |site| {
                let Expr::Call { args, .. } = expr(site) else { return false };
                args.iter().any(|arg| matches!(*expr(arg.value), Expr::AddrOf(base) if same(base))
                    && unused(c, name, sid, arg.value) && earlier_output(site, arg.value))
            };
            if !publication_call(c, sid).is_some_and(prior) { return false; }
        }
    }
    fresh && unused(c, name, publish, addr)
}
