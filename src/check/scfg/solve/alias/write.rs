//! Storage affected while evaluating an operand of a call or literal.
use super::*;

// The left side names the local slot itself. A sibling string or slice
// can borrow from a table without putting this scalar inside the table.
pub(super) fn inline_slot(
    c: &Checked, cfg: &Scfg, st: &State, dst: &ScfgPlace, root: u64, key: u64,
) -> bool {
    if dst.root_kind != SC_ROOT_LOCAL || dst.projection_len != 1 || st.saturated || st.is_addressed(root) {
        return false;
    }
    if key == root || saturated_path(key) || st.deps.iter().any(|d| d.physical()
        && (d.place == key || d.place == root && (d.kind != 0 || d.address))) { return false; }
    let Some(pr) = cfg.projections.get(dst.projection_start as usize) else { return false };
    if pr.kind != SC_PROJ_FIELD || pr.origin_expr == SC_NO { return false; }
    let field = ExprId(pr.origin_expr);
    let Expr::Field { base, .. } = *c.program.arena.get_expr(field).0 else { return false };
    matches!(c.expr_res.get(&field), Some(ExprRes::FieldAccess(_, i)) if *i as u32 == pr.value)
        && is_scalar_ty(c, c.ty_of(field)) && matches!(c.types.get(c.ty_of(base)), Ty::Struct(_))
        && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_)))
        && matches!(c.program.arena.get_expr(base).0, Expr::Ident(_)) && expr_key(c, cfg, base, 0) == root
        && storage(c, c.ty_of(base), &mut 64) & (OWNED | EXTERNAL) == 0
        && local_copy(cfg, root)
}

pub(super) fn local_copy(cfg: &Scfg, root: u64) -> bool {
    // Method receivers can produce a loan without an explicit address.
    !cfg.ops.iter().any(|op| op.kind == SC_CALL && root_key(cfg, op.place) == root
        || matches!(op.kind, SC_COPY | SC_MOVE) && matches!(op.flags, SC_BIND_PAYLOAD | SC_BIND_INTERIOR)
            && root_key(cfg, op.dst) == root)
}

// Only Vec and Buf have a checked storage pointer whose copies stay tied to the owner.
// Their direct realloc replaces the backing without moving the receiver's pointer slot.
pub(super) fn direct_reallocation(c: &Checked, cfg: &Scfg, dst: &ScfgPlace, rhs: ExprId) -> bool {
    if dst.projection_len != 1 || dst.root_kind != SC_ROOT_PARAM || dst.root != 0 {
        return false;
    }
    let Some(field) = cfg.projections.get(dst.projection_start as usize) else { return false };
    if field.kind != SC_PROJ_FIELD || field.value != 0 {
        return false;
    }
    let Some(ExprRes::SelfField(owner, 0)) = c.expr_res.get(&ExprId(field.origin_expr)) else { return false };
    let a = &c.program.arena;
    let Expr::Trust { body, .. } = a.get_expr(rhs).0 else { return false };
    let [stmt] = body.as_slice() else { return false };
    let crate::ast::Stmt::Expr(result) = *a.get_stmt(*stmt).0 else { return false };
    let uncast = |id| match *a.get_expr(id).0 {
        Expr::Cast { inner, .. } => inner,
        _ => id,
    };
    let call = uncast(result);
    let Expr::Call { args, .. } = a.get_expr(call).0 else { return false };
    let [ptr, size] = args.as_slice() else { return false };
    if !matches!(
        super::super::super::summary::resolved_call(c, call.0),
        Some(ExprRes::Builtin(Builtin::Rt(crate::mir::RuntimeFn::Realloc)))
    ) {
        return false;
    }
    if !matches!(c.expr_res.get(&uncast(ptr.value)), Some(ExprRes::SelfField(s, 0)) if s == owner) {
        return false;
    }
    let modules = &c.program.modules;
    if crate::check::vec_buf_record(&c.types, *owner, |i| &modules[i].name, |i| modules[i].is_std).is_none() {
        return false;
    }
    // Blocks, nested calls and unknown size computations retain the full alias check.
    match *a.get_expr(size.value).0 {
        Expr::Binary { lhs, rhs, .. } => scalar_leaf(c, lhs) && scalar_leaf(c, rhs),
        _ => scalar_leaf(c, size.value),
    }
}

pub(super) const STRING: u8 = 1;
pub(super) const BYTE: u8 = 2;
pub(super) const EXTERNAL: u8 = 4;
const OWNED: u8 = 8;

// Disjoint owners can share immutable string bytes. A write to an actual
// byte buffer can still invalidate one of those strings. Other descriptors
// may refer to arbitrary storage, including a sibling field.
pub(super) fn storage(c: &Checked, ty: crate::types::TyId, budget: &mut u8) -> u8 {
    if ty == c.types.u8_ { return BYTE; }
    if is_scalar_ty(c, ty) { return 0; }
    let vector = c.vec_buf_elem(ty).filter(|v| !v.1);
    if let Some((_, _, elem)) = vector && is_scalar_ty(c, elem) {
        return OWNED | if elem == c.types.u8_ { BYTE } else { 0 };
    }
    if *budget == 0 { return EXTERNAL; }
    *budget -= 1;
    if let Some((_, _, elem)) = vector {
        return OWNED | storage(c, elem, budget);
    }
    match c.types.get(ty) {
        Ty::Str => STRING,
        Ty::Array { len: 0, .. } => 0,
        Ty::Array { inner, .. } | Ty::Opt(inner) => storage(c, *inner, budget),
        Ty::Struct(sid) => {
            let info = &c.types.structs[sid.0 as usize];
            if crate::check::safety_util::std_short_name(&c.program.modules, info.module) == Some("map") {
                match info.name.as_str() {
                    "StrMap" => return OWNED | STRING,
                    "U64Map" => return OWNED,
                    _ => {}
                }
            }
            info.fields.iter().fold(0, |bits, f| bits | storage(c, f.ty, budget))
        }
        Ty::Enum(eid) => c.types.enums[eid.0 as usize].variants.iter().flat_map(|v| &v.fields)
            .fold(0, |bits, (_, ty, _)| bits | storage(c, *ty, budget)),
        _ => EXTERNAL,
    }
}

// Only dependencies for pointer-free storage can share the array root without
// hiding a nested pointee alias. Deeper edges remain conservative in the caller.
pub(super) fn direct_slot_dep(c: &Checked, eid: ExprId, d: &Dep) -> bool {
    let Expr::AddrOf(inner) = *c.program.arena.get_expr(eid).0 else {
        return false;
    };
    d.kind == 1 && storage(c, c.ty_of(inner), &mut 64) & !BYTE == 0
}

pub(super) fn record(out: &mut Vec<u64>, key: u64, mut fields: u64) {
    if key == u64::MAX {
        return;
    }
    if fields == 0 || fields & (1 << 63) != 0 {
        out.push(key);
        return;
    }
    while fields != 0 {
        out.push(compose_field(key, u64::from(fields.trailing_zeros())));
        fields &= fields - 1;
    }
}

// A pointer-valued call, field or dereference can have a different target from
// its syntactic root. Use its evaluated value to recover the stored pointer.
fn pointer_value(c: &Checked, cfg: &Scfg, id: ExprId, key: u64) -> u64 {
    if matches!(c.program.arena.get_expr(id).0, Expr::Ident(_)) {
        return key;
    }
    cfg.ops
        .iter()
        .rev()
        .find_map(|op| {
            if op.origin_expr != id.0
                || op.dst == SC_NO
                || !matches!(op.kind, SC_ASSIGN | SC_MOVE | SC_COPY | SC_BORROW | SC_CALL)
            {
                return None;
            }
            let dst = place_key(cfg, op.dst);
            (root_kind(dst) == SC_ROOT_TEMP && dst == root_only(dst)).then_some(dst)
        })
        .unwrap_or(key)
}

// A non-owning descriptor replacement can be a scalar mutation. Follow the
// address of the descriptor without treating its old elements as overwritten.
pub(super) fn argument(c: &Checked, cfg: &Scfg, st: &State, id: ExprId, full: bool, fields: u64, out: &mut Vec<u64>) {
    let mut first = out.len();
    if let Expr::AddrOf(inner) = *c.program.arena.get_expr(id).0 {
        record_target(c, cfg, st, inner, out);
    } else {
        let key = expr_key(c, cfg, id, 0);
        record(out, key, fields);
        if matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. }) {
            let src = pointer_value(c, cfg, id, key);
            if src == u64::MAX {
                return;
            }
            first = out.len();
            for d in st.deps.iter().filter(|d| d.place == src && d.physical()) {
                record(out, d.target, fields);
            }
        }
    }
    // Only a write through the descriptor can reach its backing.
    if full {
        reach::extend(&st.deps, out, first, reach::Edges::Backing);
    }
}

fn record_target(c: &Checked, cfg: &Scfg, st: &State, mut id: ExprId, out: &mut Vec<u64>) {
    let key = expr_key(c, cfg, id, 0);
    record(out, key, 0);
    while let Expr::Field { base, .. } | Expr::Deref(base) = *c.program.arena.get_expr(id).0 {
        if matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. }) {
            let prefix = expr_key(c, cfg, base, 0);
            let src = pointer_value(c, cfg, base, prefix);
            if src == u64::MAX {
                return;
            }
            for d in st.deps.iter().filter(|d| d.place == src && d.physical()) {
                let projected = copy_dep_place(key, d.target, prefix).unwrap_or(d.target);
                record(out, projected, 0);
            }
            return;
        }
        id = base;
    }
}
// The summary records only a shallow receiver field. It is exact for a
// scalar-only receiver, which cannot alias a sibling through a pointer.
pub(super) fn receiver_fields(c: &Checked, sig: &crate::check::FnSig, fields: u64) -> u64 {
    if fields == 0 || fields & (1 << 63) != 0 || sig.recv_enum.is_some() {
        return 0;
    }
    let Some(receiver) = sig.recv.and_then(|sid| c.types.structs.get(sid.0 as usize)) else {
        return 0;
    };
    if receiver.fields.iter().any(|f| !is_scalar_ty(c, f.ty)) {
        return 0;
    }
    fields
}

fn nested_statements(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, body: &[crate::ast::StmtId], out: &mut Effects, depth: u8,
) {
    use crate::ast::Stmt;
    if depth >= 16 {
        return;
    }
    for &sid in body {
        match c.program.arena.get_stmt(sid).0 {
            Stmt::Expr(e)
            | Stmt::Return(Some(e))
            | Stmt::With(e)
            | Stmt::UseBind { value: e, .. }
            | Stmt::DeclVar { value: Some(e), .. } => nested_mutations(c, cfg, st, sum, *e, out, depth + 1),
            Stmt::Assign { target, value, .. } => {
                record_target(c, cfg, st, *target, &mut out.writes);
                nested_mutations(c, cfg, st, sum, *target, out, depth + 1);
                nested_mutations(c, cfg, st, sum, *value, out, depth + 1);
            }
            Stmt::IncDec { target, .. } => {
                record_target(c, cfg, st, *target, &mut out.writes);
            }
            Stmt::Defer(body) | Stmt::Trust { body, .. } => nested_statements(c, cfg, st, sum, body, out, depth + 1),
            Stmt::If { cond, then_body, elifs, else_body, .. } => {
                nested_mutations(c, cfg, st, sum, *cond, out, depth + 1);
                nested_statements(c, cfg, st, sum, then_body, out, depth + 1);
                for (_, cond, body) in elifs {
                    nested_mutations(c, cfg, st, sum, *cond, out, depth + 1);
                    nested_statements(c, cfg, st, sum, body, out, depth + 1);
                }
                nested_statements(c, cfg, st, sum, else_body, out, depth + 1);
            }
            Stmt::While { cond, body, .. } => {
                nested_mutations(c, cfg, st, sum, *cond, out, depth + 1);
                nested_statements(c, cfg, st, sum, body, out, depth + 1);
            }
            Stmt::ForRange { start, end, filter, body, .. } => {
                for id in [start, end].into_iter().chain(filter) {
                    nested_mutations(c, cfg, st, sum, *id, out, depth + 1);
                }
                nested_statements(c, cfg, st, sum, body, out, depth + 1);
            }
            Stmt::ForIter { iter, filter, body, .. } => {
                for id in [iter].into_iter().chain(filter) {
                    nested_mutations(c, cfg, st, sum, *id, out, depth + 1);
                }
                nested_statements(c, cfg, st, sum, body, out, depth + 1);
            }
            Stmt::Match { scrut, arms } => {
                nested_mutations(c, cfg, st, sum, *scrut, out, depth + 1);
                for arm in arms {
                    nested_statements(c, cfg, st, sum, &arm.body, out, depth + 1);
                }
            }
            _ => {}
        }
    }
}

pub(super) fn nested_mutations(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, eid: ExprId, out: &mut Effects, depth: u8,
) {
    if depth >= 16 {
        return;
    }
    let expr = c.program.arena.get_expr(eid).0;
    if out.indexed && let Expr::Index { base, .. } | Expr::Slice { base, .. } = expr {
        out.read(c, cfg, st, eid, *base);
    }
    match expr {
        Expr::Call { callee, .. } => {
            let cs = call_summary(c, sum, eid.0);
            let mut_mask = cs.mut_p | cs.scalar_mut | cs.close_p;
            let fields = call_sig(c, *callee).map_or(0, |sig| receiver_fields(c, sig, cs.scalar_self_fmask));
            if implicit_receiver(c, *callee) && !cs.is_arena && mut_mask & 1 != 0 {
                record(&mut out.writes, (SC_ROOT_PARAM as u64) << 56, fields);
            }
            if let Expr::Field { base, .. } = c.program.arena.get_expr(*callee).0 {
                nested_mutations(c, cfg, st, sum, *base, out, depth + 1);
                if !cs.is_arena && (cs.ret_a & 1 == 0 || cs.ret_b & 1 != 0) && mut_mask & 1 != 0 {
                    let full = (cs.mut_p | cs.close_p) & 1 != 0;
                    argument(c, cfg, st, *base, full, if full { 0 } else { fields }, &mut out.writes);
                }
            }
            for (i, arg) in actual_args(c, eid.0).enumerate() {
                nested_mutations(c, cfg, st, sum, arg.expr, out, depth + 1);
                let pi = arg.param.unwrap_or(i);
                let slot = sum.slot_facts(cs, pi + 1);
                // An indexed scalar passed by value cannot replace its source.
                if is_scalar_ty(c, c.ty_of(arg.expr)) && matches!(c.program.arena.get_expr(arg.expr).0, Expr::Index { .. }) {
                    continue;
                }
                if (!slot.ret_a || slot.ret_b)
                    && !arena_ty(c, c.ty_of(arg.expr))
                    && (slot.mut_p || slot.scalar_mut || slot.close_p)
                {
                    let full = slot.mut_p || slot.close_p;
                    let start = out.writes.len();
                    argument(c, cfg, st, arg.expr, full, 0, &mut out.writes);
                    out.address(c, cfg, arg.expr, start);
                }
            }
            for gi in 0..63 {
                if cs.glob_mut & (1 << gi) != 0 {
                    out.writes.push((SC_ROOT_GLOBAL as u64) << 56 | gi);
                }
            }
        }
        Expr::Field { base, .. } | Expr::Deref(base) | Expr::AddrOf(base) | Expr::Try(base) => {
            nested_mutations(c, cfg, st, sum, *base, out, depth + 1)
        }
        Expr::GenericRef { base, .. } | Expr::Cast { inner: base, .. } | Expr::Unary { inner: base, .. } => {
            nested_mutations(c, cfg, st, sum, *base, out, depth + 1)
        }
        Expr::Binary { lhs, rhs, .. } | Expr::Coalesce { lhs, rhs } => {
            nested_mutations(c, cfg, st, sum, *lhs, out, depth + 1);
            nested_mutations(c, cfg, st, sum, *rhs, out, depth + 1);
        }
        Expr::Index { base, idx, .. } => {
            nested_mutations(c, cfg, st, sum, *base, out, depth + 1);
            nested_mutations(c, cfg, st, sum, *idx, out, depth + 1);
        }
        Expr::Slice { base, start, end } => {
            nested_mutations(c, cfg, st, sum, *base, out, depth + 1);
            if let Some(x) = start {
                nested_mutations(c, cfg, st, sum, *x, out, depth + 1);
            }
            if let Some(x) = end {
                nested_mutations(c, cfg, st, sum, *x, out, depth + 1);
            }
        }
        Expr::InList { val, items } => {
            nested_mutations(c, cfg, st, sum, *val, out, depth + 1);
            for item in items {
                nested_mutations(c, cfg, st, sum, *item, out, depth + 1);
            }
        }
        Expr::ChainedCmp { vals: items, .. } | Expr::ArrayLit(items) => {
            for x in items {
                nested_mutations(c, cfg, st, sum, *x, out, depth + 1);
            }
        }
        Expr::StructLit { fields, .. } => {
            for f in fields {
                nested_mutations(c, cfg, st, sum, f.value, out, depth + 1);
            }
        }
        Expr::IfExpr { cond, then_body, elifs, else_body, .. } => {
            nested_mutations(c, cfg, st, sum, *cond, out, depth + 1);
            nested_statements(c, cfg, st, sum, then_body, out, depth + 1);
            for (_, cond, body) in elifs {
                nested_mutations(c, cfg, st, sum, *cond, out, depth + 1);
                nested_statements(c, cfg, st, sum, body, out, depth + 1);
            }
            nested_statements(c, cfg, st, sum, else_body, out, depth + 1);
        }
        Expr::Trust { body, .. } => nested_statements(c, cfg, st, sum, body, out, depth + 1),
        Expr::MatchExpr { scrut, arms } => {
            nested_mutations(c, cfg, st, sum, *scrut, out, depth + 1);
            for arm in arms {
                nested_statements(c, cfg, st, sum, &arm.body, out, depth + 1);
            }
        }
        Expr::Catch { inner, arms, .. } => {
            nested_mutations(c, cfg, st, sum, *inner, out, depth + 1);
            for arm in arms {
                nested_statements(c, cfg, st, sum, &arm.body, out, depth + 1);
            }
        }
        Expr::FStr(parts) => {
            for p in parts {
                if let crate::ast::FPart::Expr(x, _) = p {
                    nested_mutations(c, cfg, st, sum, *x, out, depth + 1);
                }
            }
        }
        _ => {}
    }
}

// Summary bits alone cannot certify a read. In particular, a deferred
// action or a write through an iterator binding may lack a parameter bit.
fn reads_only(c: &Checked, facts: &Facts, call: ExprId, d: u8, budget: &mut usize) -> bool {
    let Expr::Call { callee, .. } = *c.program.arena.get_expr(call).0 else { return false };
    let Some(sig) = call_sig(c, callee) else { return false };
    match c.expr_res.get(&callee) {
        Some(ExprRes::Fn(_)) if sig.recv.is_none() && sig.recv_enum.is_none() => {}
        Some(ExprRes::MethodCall { .. }) if sig.recv.is_some() => {
            let Expr::Field { base, .. } = *c.program.arena.get_expr(callee).0 else { return false };
            if !matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. }) { return false; }
        }
        _ => return false,
    }
    let fid = &sig.id;
    if super::super::super::summary::is_close(sig) || sig.has_trust || sig.has_arena_trust || sig.fallible
        || sig.declared_effects.0 | sig.inferred_effects.0 != 0 || !is_scalar_ty(c, sig.ret)
        || sig.params.len() >= 64 || sig.defaults.iter().any(Option::is_some) { return false; }
    // A by-value owner can run its close method on exit.
    if sig.params.iter().any(|p| facts.moves(p.1) || facts.owns(p.1)) { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    id == fid && reqs.is_empty() && ens.is_empty() && !body.is_empty() && read_block(c, facts, body, d, budget)
}

// Only callees have private locals. Keep caller blocks with assignments
// out of the proof, including those nested in bounds and comparisons.
pub(super) fn read_expr(
    c: &Checked, facts: &Facts, id: ExprId, d: u8, budget: &mut usize, caller: bool,
) -> bool {
    if d > 24 || *budget == 0 { return false; }
    *budget -= 1;
    let n = d + 1;
    let mut child = |e| read_expr(c, facts, e, n, budget, caller);
    match c.program.arena.get_expr(id).0 {
        Expr::Int(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::Ident(_) => true,
        Expr::ChainedCmp { vals, .. } => vals.iter().all(|e| child(*e)),
        Expr::InList { val, items } => child(*val)
            && items.iter().all(|e| child(*e)),
        Expr::Field { base, .. } | Expr::Unary { inner: base, .. } | Expr::Cast { inner: base, .. } =>
            child(*base),
        Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. } =>
            child(*lhs) && child(*rhs),
        Expr::IfExpr { cond_bind: None, cond, then_body, elifs, else_body } =>
            !caller && elifs.is_empty() && child(*cond)
                && read_block(c, facts, then_body, n, budget) && read_block(c, facts, else_body, n, budget),
        Expr::Call { callee, args, .. } => child(*callee) && args.iter().all(|a| child(a.value))
            && reads_only(c, facts, id, n, budget),
        _ => false,
    }
}

fn read_block(
    c: &Checked, facts: &Facts, body: &[crate::ast::StmtId], d: u8, budget: &mut usize,
) -> bool {
    use crate::ast::Stmt;
    if d > 24 || body.len() > *budget { return false; }
    *budget -= body.len();
    let n = d + 1;
    body.iter().all(|&s| match c.program.arena.get_stmt(s).0 {
        Stmt::Expr(e) | Stmt::Return(Some(e)) => read_expr(c, facts, *e, n, budget, false),
        Stmt::Assign { target, value, .. } => {
            let ty = c.ty_of(*value);
            matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                && matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_))
                && !facts.moves(ty) && !facts.owns(ty)
                && match *c.program.arena.get_expr(*value).0 {
                    Expr::AddrOf(id) => read_expr(c, facts, id, n, budget, false),
                    _ => read_expr(c, facts, *value, n, budget, false),
                }
        }
        Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } =>
            elifs.is_empty() && read_expr(c, facts, *cond, n, budget, false)
                && read_block(c, facts, then_body, n, budget) && read_block(c, facts, else_body, n, budget),
        Stmt::IncDec { target, .. } => is_scalar_ty(c, c.ty_of(*target))
            && matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
            && matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_)),
        Stmt::While { bind: None, cond, invs, body } => invs.is_empty()
            && read_expr(c, facts, *cond, n, budget, false) && read_block(c, facts, body, n, budget),
        Stmt::ForRange { start, end, filter: None, invs, body, .. } => invs.is_empty()
            && read_expr(c, facts, *start, n, budget, false) && read_expr(c, facts, *end, n, budget, false)
            && read_block(c, facts, body, n, budget),
        _ => false,
    })
}
