//! Prove which parts of a value a callee can observe during an alias check.
use super::*;

// Lowering can put the evaluated receiver in a temporary. Recover the
// indexed source before comparing it with a mutable slice.
pub(super) fn indexed_receiver(c: &Checked, op: ScfgOp) -> Option<ExprId> {
    if op.place == SC_NO { return None; }
    let mut id = call::receiver(c, op)?;
    if let Expr::AddrOf(cell) = *c.program.arena.get_expr(id).0 { id = cell; }
    matches!(c.program.arena.get_expr(id).0, Expr::Index { .. }).then_some(id)
}

pub(super) fn plain_slice(d: &Dep) -> bool {
    d.kind == 1 && d.generation == 0 && !d.address && !d.conditional && !d.epoch && !d.carried && d.storage.is_none()
}

// A local slice field can already have an exact backing loan. Those
// targets participate in the same pairwise checks as the descriptors.
pub(super) fn local_slice(c: &Checked, st: &State, id: ExprId, key: u64) -> bool {
    if root_kind(key) != SC_ROOT_LOCAL || key == root_only(key) || key & (1 << 52) != 0
        || !matches!(c.program.arena.get_expr(id).0, Expr::Field { .. })
        || !matches!(c.types.get(c.ty_of(id)), Ty::Slice { inner, .. } if is_scalar_ty(c, *inner)) {
        return false;
    }
    let mut deps = st.deps.iter().filter(|d| d.place == key);
    let Some(d) = deps.next() else { return false };
    deps.next().is_none() && plain_slice(d) && root_kind(d.target) == SC_ROOT_LOCAL
        && d.target == root_only(d.target) && !st.deps.iter().any(|s| root_only(s.place) == d.target)
}

// Prove that a copy can only inspect lengths and addresses. A callee
// that loads a descriptor from its output also reads the stored loan.
// Arithmetic beside a copied record cannot inspect a view descriptor.
fn copy_value(c: &Checked, id: ExprId, depth: u8, descriptors: bool) -> bool {
    if depth > 12 || !descriptors && !is_scalar_ty(c, c.ty_of(id)) { return false; }
    match *c.program.arena.get_expr(id).0 {
        Expr::Int(_) => true,
        Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) && is_scalar_ty(c, c.ty_of(id)),
        Expr::Field { base, .. } => descriptors
            && matches!(c.expr_res.get(&id), Some(ExprRes::SliceLen | ExprRes::SlicePtr))
            && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))),
        Expr::Binary { lhs, rhs, .. } => copy_value(c, lhs, depth + 1, descriptors)
            && copy_value(c, rhs, depth + 1, descriptors),
        _ => false,
    }
}

pub(in crate::check::scfg::solve) fn copies_bytes(c: &Checked, fid: u32) -> bool {
    use crate::ast::{AssignOp, Stmt};
    let Some(f) = c.fns.get(fid as usize) else { return false };
    let [(dst, dt, false), (src, st, false)] = f.params.as_slice() else { return false };
    if *dt != c.types.bytes || f.recv.is_some() || f.recv_enum.is_some() || f.fallible || f.ret != c.types.u64_
        || !matches!(c.types.get(*st), Ty::Slice { inner, is_const: true } if *inner == c.types.u8_)
        || f.defaults.iter().any(Option::is_some) { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    if *id != f.id || !reqs.is_empty() || !ens.is_empty() { return false; }
    let &[init, limit, copy, result] = body.as_slice() else { return false };
    let arena = &c.program.arena;
    let local = |id| match c.expr_res.get(&id) {
        Some(ExprRes::Local(name)) => Some(name),
        _ => None,
    };
    let field = |id, kind| {
        let Expr::Field { base, .. } = *arena.get_expr(id).0 else { return None };
        if !matches!((kind, c.expr_res.get(&id)),
            (true, Some(ExprRes::SlicePtr)) | (false, Some(ExprRes::SliceLen))) { return None; }
        local(base)
    };
    // The copy count must be bounded by both windows.
    let Stmt::Assign { target, op: AssignOp::Set, value: a } = *arena.get_stmt(init).0 else { return false };
    let Stmt::Assign { target: cap, op: AssignOp::Min, value: b } = *arena.get_stmt(limit).0 else { return false };
    let Some(count) = local(target) else { return false };
    if local(cap) != Some(count) || c.ty_of(target) != c.types.u64_
        || !matches!((field(a, false), field(b, false)), (Some(p), Some(q))
            if (p == dst && q == src) || (p == src && q == dst)) { return false; }
    let (Stmt::Expr(ret) | Stmt::Return(Some(ret))) = *arena.get_stmt(result).0 else { return false };
    if local(ret) != Some(count) { return false; }
    let Stmt::Trust { body, .. } = arena.get_stmt(copy).0 else { return false };
    let &[branch] = body.as_slice() else { return false };
    let Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } = arena.get_stmt(branch).0
        else { return false };
    if !elifs.is_empty() || !else_body.is_empty() || !copy_value(c, *cond, 0, true) { return false; }
    let &[stmt] = then_body.as_slice() else { return false };
    let Stmt::Expr(e) = *arena.get_stmt(stmt).0 else { return false };
    let Expr::Call { args, .. } = arena.get_expr(e).0 else { return false };
    let [d, s, n] = args.as_slice() else { return false };
    let resolved = super::super::super::summary::resolved_call(c, e.0);
    matches!(resolved, Some(ExprRes::Builtin(Builtin::MemCopy))) && local(n.value) == Some(count)
        && field(d.value, true) == Some(dst) && field(s.value, true) == Some(src)
}

// A nested write in a slice bound must not be hidden by the copy proof.
fn window(c: &Checked, id: ExprId) -> Option<ExprId> {
    let Expr::Slice { base, start, end } = *c.program.arena.get_expr(id).0 else { return None };
    [start, end].into_iter().flatten().all(|e| copy_value(c, e, 0, true)).then_some(base)
}

// A slice of a stable byte view cannot point into a later inline
// array. Local aliases must have a single source, including on back edges.
fn input_bytes(c: &Checked, cfg: &Scfg, st: &State, mut id: ExprId) -> bool {
    for _ in 0..8 {
        if let Some(base) = window(c, id) { id = base; continue; }
        let ty = c.ty_of(id);
        if ty != c.types.str_
            && !matches!(c.types.get(ty), Ty::Slice { is_const: true, inner } if *inner == c.types.u8_) {
            return false;
        }
        if !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) { return false; }
        let key = expr_key(c, cfg, id, 0);
        if root_kind(key) == SC_ROOT_PARAM { return copy::incoming_parameter(c, cfg, st, id, key); }
        if root_kind(key) != SC_ROOT_LOCAL || key != root_only(key) || st.is_addressed(key) { return false; }
        let mut binding = None;
        for o in &cfg.ops {
            if o.kind == SC_SWAP && (root_key(cfg, o.src) == key || root_key(cfg, o.place) == key) { return false; }
            if root_key(cfg, o.dst) != key { continue; }
            if o.origin_expr == SC_NO || binding.is_some() || cfg.places[o.dst as usize].projection_len != 0 {
                return false;
            }
            let source = ExprId(o.origin_expr);
            // A typed declaration copies the descriptor from a slice or a named view.
            let typed = o.kind == SC_COPY && o.subkind == 0 && o.place == SC_NO && o.flags == 0
                && c.ty_of(source) == ty
                && matches!(c.program.arena.get_expr(source).0, Expr::Slice { .. } | Expr::Ident(_));
            if !typed && (o.kind != SC_ASSIGN || o.subkind != op_code(crate::ast::AssignOp::Set)) {
                return false;
            }
            binding = Some(source);
        }
        let Some(value) = binding else { return false };
        id = value;
    }
    false
}

fn copy_args(c: &Checked, call: u32) -> Option<(ExprId, ExprId)> {
    let mut args = actual_args(c, call);
    let (a, b) = (args.next()?, args.next()?);
    if args.next().is_some() { return None; }
    let (dst, src) = match (a.param?, b.param?) {
        (0, 1) => (a, b),
        (1, 0) => (b, a),
        _ => return None,
    };
    let base = window(c, dst.expr)?;
    matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))).then_some((base, src.expr))
}

pub(super) fn byte_windows(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp) -> bool {
    if st.saturated || op.place != SC_NO { return false; }
    let Some(ExprRes::Fn(fid)) = super::super::super::summary::resolved_call(c, op.origin_expr) else { return false };
    let Some((base, src)) = copy_args(c, op.origin_expr) else { return false };
    let Some(f) = cfg.function(c) else { return false };
    if f.has_trust || f.has_arena_trust
        || (f.declared_effects.0 | f.inferred_effects.0) & crate::types::Effects::MEM.0 != 0
        || !copies_bytes(c, fid.0) || !input_bytes(c, cfg, st, src) { return false; }
    let key = expr_key(c, cfg, base, 0);
    let ty = c.ty_of(base);
    // An incoming view cannot reach storage allocated in this frame.
    root_kind(key) == SC_ROOT_LOCAL && key == root_only(key)
        && matches!(c.types.get(ty), Ty::Array { inner, .. } if *inner == c.types.u8_)
}

pub(in super::super) fn index_projection<'a>(cfg: &'a Scfg, p: &ScfgPlace) -> Option<&'a ScfgProjection> {
    let start = p.projection_start as usize;
    cfg.projections[start..start + p.projection_len as usize].iter().find(|pr| pr.kind == SC_PROJ_INDEX)
}

pub(super) fn reserved_store(c: &Checked, cfg: &Scfg, p: &ScfgPlace, key: u64, writes: &[u64]) -> bool {
    if writes.is_empty() { return false; }
    let Some(index) = index_projection(cfg, p) else { return false };
    if index.origin_expr == SC_NO { return false; }
    let Expr::Index { base, .. } = *c.program.arena.get_expr(ExprId(index.origin_expr)).0 else { return false; };
    reserved_sibling(c, key, base, writes)
}

// The pending address into a vector pins its owner across the index and
// the right side of a store. Distinct inline scalar buffers can be split.
// A pointer or a loaded element can carry a reference into its sibling.
pub(super) fn reserved_sibling(c: &Checked, key: u64, base: ExprId, writes: &[u64]) -> bool {
    let tag = field_tag(key);
    if key == u64::MAX || tag == 0 || parent_tag(tag) != 0 || key & (1 << 52) != 0 { return false; }
    let Some((_, indirect, elem)) = c.vec_buf_elem(c.ty_of(base)) else { return false };
    let root = root_only(key);
    let (sid, direct) = match c.expr_res.get(&base) {
        Some(ExprRes::SelfField(sid, _)) => (*sid, true),
        Some(ExprRes::FieldAccess(sid, _)) => {
            let Expr::Field { base: parent, .. } = *c.program.arena.get_expr(base).0 else { return false };
            (*sid, root == (SC_ROOT_PARAM as u64) << 56 || matches!(c.types.get(c.ty_of(parent)), Ty::Struct(_)))
        }
        _ => return false,
    };
    writes.iter().any(|&other| {
        if root_only(other) != root || overlap(key, other) { return false; }
        let field = field_tag(other);
        if field == 0 || parent_tag(field) != 0 { return true; }
        let fields = &c.types.structs[sid.0 as usize].fields;
        let Some(f) = fields.get(last_field(field) as usize) else { return true };
        let Some((_, ptr, item)) = c.vec_buf_elem(f.ty) else { return false };
        !direct || indirect || ptr || !is_scalar_ty(c, elem) || !is_scalar_ty(c, item)
    })
}

// A method that only chooses between string literals carries no loan
// from its receiver. The evaluated result and nested writes stay in the check.
pub(super) fn literal_choice(c: &Checked, facts: &Facts, sum: &Summary, op: ScfgOp, call: ExprId) -> bool {
    use crate::ast::{Stmt, StmtId};
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else { return false };
    if !sum.converged || c.ty_of(call) != c.types.str_ || args.is_empty() || args.len() >= 64
        || !args.iter().all(|a| matches!(arena.get_expr(a.value).0, Expr::Str(_))) { return false; }
    // A sibling write could conflict while the selector evaluates its receiver.
    if op.place == SC_NO || op.target >= 64 { return false; }
    let Some(recv) = call::receiver(c, op) else { return false };
    if !matches!(arena.get_expr(recv).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&recv), Some(ExprRes::Local(_))) { return false; }
    if actual_args(c, op.origin_expr).any(|a| a.expr != call && !matches!(arena.get_expr(a.expr).0,
        Expr::Str(_) | Expr::Bool(_) | Expr::Int(_) | Expr::Char(_))) { return false; }
    let Some(ExprRes::MethodCall { func, .. }) = c.expr_res.get(callee) else { return false };
    let Expr::Field { base, .. } = *arena.get_expr(*callee).0 else { return false };
    if !matches!(arena.get_expr(base).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) { return false; }
    let i = func.0 as usize;
    let Some(cs) = sum.fns.get(i) else { return false };
    if cs.ret_all || cs.glob_all || cs.ret_b == 0 || cs.ret_b & 1 != 0
        || cs.mut_p | cs.scalar_mut | cs.ret_a | cs.glob_mut | cs.glob_p | cs.close_p | cs.invoke_p != 0 {
        return false;
    }
    let f = &c.fns[i];
    if f.fallible || f.has_trust || f.has_arena_trust || f.declared_effects.0 | f.inferred_effects.0 != 0
        || f.params.len() != args.len() || f.defaults.iter().any(Option::is_some)
        || f.params.iter().any(|p| p.1 != c.types.str_) { return false; }
    let Some((fid, _, req, ens, body)) = c.fn_bodies.get(i) else { return false };
    if fid != func || !req.is_empty() || !ens.is_empty() || body.len() != 1 { return false; }
    let Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } = arena.get_stmt(body[0]).0 else {
        return false;
    };
    let choice = |body: &[StmtId]| {
        let [stmt] = body else { return false };
        let Stmt::Expr(id) = *arena.get_stmt(*stmt).0 else { return false };
        matches!(c.expr_res.get(&id), Some(ExprRes::Local(n)) if f.params.iter().any(|p| p.0 == *n))
    };
    let mut budget = 384;
    choice(then_body) && choice(else_body) && read::expr(c, facts, *cond, 0, &mut budget, true)
        && elifs.iter().all(|(n, id, body)| n.is_none() && choice(body)
            && read::expr(c, facts, *id, 0, &mut budget, true))
}

// An inline array element is a scalar copy only if computing its index
// cannot follow a view or mutate another argument.
fn copy_projection(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, id: ExprId, copied: u64, allow_pointer: bool,
) -> bool {
    let arena = &c.program.arena;
    let (base, index) = match *arena.get_expr(id).0 {
        Expr::Field { base, .. } if matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) => (base, None),
        Expr::Index { base, idx, checked: false } => (base, Some(idx)),
        _ => return false,
    };
    if !matches!(arena.get_expr(base).0, Expr::Ident(_)) { return false; }
    let Some(ExprRes::Local(name)) = c.expr_res.get(&base) else { return false };
    let ty = c.ty_of(base);
    let field = c.ty_of(id);
    if let Some(idx) = index {
        if !matches!(c.types.get(ty), Ty::Array { inner, .. } if *inner == field)
            || !copy_value(c, idx, 0, false) { return false; }
    } else if allow_pointer && matches!(c.types.get(field), Ty::Ptr { .. }) {
        // Keep the method receiver outside the local pointer-load proof.
        let receiver = name == "self" && cfg.function(c).is_some_and(|f| f.recv.is_some() || f.recv_enum.is_some());
        return !receiver && c.types.struct_id_of(ty).is_some();
    } else if !matches!(c.types.get(ty), Ty::Struct(_)) { return false; }
    if !is_scalar_ty(c, field) { return false; }
    let root = expr_key(c, cfg, base, 0);
    root == copied || root_kind(root) == SC_ROOT_LOCAL && root == root_only(root)
        && !facts.owns(ty) && !facts.moves(ty) && !st.is_addressed(root)
        && !st.deps.iter().any(|d| root_only(d.place) == root && d.kind >= TABLE)
        && write::local_copy(cfg, root)
}

// Even a plain read can supply an address via a pointer or identity
// cast. Later uses cannot reach this call if no branch crosses back.
fn first_address(cfg: &Scfg, current: u32, addr: ExprId, id: ExprId, root: u64) -> bool {
    let Some(i) = current.checked_sub(1) else { return false };
    let Some(call) = cfg.ops.get(i as usize) else { return false };
    let mut later = false;
    for (j, op) in cfg.ops.iter().enumerate() {
        let other = match op.kind {
            SC_BORROW => op.origin_expr != addr.0 && root_key(cfg, op.place) == root,
            SC_COPY | SC_MOVE => op.origin_expr != id.0 && root_key(cfg, op.src) == root,
            _ => false,
        };
        if !other { continue; }
        if j <= i as usize { return false; }
        later = true;
        break;
    }
    if !later { return true; }
    // A return path must enter this block or one ending before the call.
    for op in &cfg.ops[current as usize..] {
        if op.kind != SC_EXIT || op.subkind != SC_BRANCH { continue; }
        for target in [op.target, op.target2] {
            if target == SC_NO { continue; }
            let Some(next) = cfg.blocks.get(target as usize) else { return false };
            if target == call.block || next.terminator_op < current || next.terminator_op == SC_NO { return false; }
        }
    }
    true
}

// Taking the address of a separate local slot does not read through
// the copied row. The output still participates in all pair checks.
fn scalar_output(c: &Checked, cfg: &Scfg, st: &State, addr: ExprId, copied: u64, pair: bool) -> bool {
    let Expr::AddrOf(id) = *c.program.arena.get_expr(addr).0 else { return false };
    if !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) { return false; }
    let ty = c.ty_of(id);
    let root = expr_key(c, cfg, id, 0);
    if root_kind(root) != SC_ROOT_LOCAL || root != root_only(root) || root == copied { return false; }
    // With only these two arguments, the writer is the only address.
    // Its backing may be shared, but it must not reach the copied slot.
    if pair && matches!(c.types.get(ty), Ty::Struct(_)) {
        return !st.deps.iter().any(|d| root_only(d.target) == copied
            || root_only(d.place) == root && d.kind >= TABLE)
            && write::local_copy(cfg, root);
    }
    if !is_scalar_ty(c, ty)
        && !matches!(c.types.get(ty), Ty::Array { inner, .. } if is_scalar_ty(c, *inner)) { return false; }
    first_address(cfg, st.current_op, addr, id, root)
        && !st.deps.iter().any(|d| root_only(d.place) == root && (d.physical() || d.kind >= TABLE))
        && write::local_copy(cfg, root)
}

// A byte copied out of a local array does not follow a descriptor stored in
// the array. Keep the array loan itself, including every possible alias.
pub(super) fn scalar_bytes(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, op: ScfgOp, i: usize, mut id: ExprId,
) -> Option<u64> {
    if st.saturated { return None; }
    let fid = super::super::super::summary::direct_call_id(c, op.origin_expr)?;
    let f = c.fns.get(fid as usize)?;
    if !sum.scalar_projections.reads_bytes_only(f.id, i) || f.has_arena_trust
        || f.params.len() != op.target as usize || f.defaults.iter().any(Option::is_some) { return None; }
    for _ in 0..8 {
        match *c.program.arena.get_expr(id).0 {
            Expr::Ident(_) if matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) => {
                id = slot::binding(c, cfg, st, id)?;
            }
            Expr::Cast { inner, .. } if c.ty_of(id) == c.types.str_ => id = inner,
            Expr::Slice { .. } => {
                let base = window(c, id)?;
                if !matches!(c.types.get(c.ty_of(base)), Ty::Array { inner, .. } if *inner == c.types.u8_) {
                    id = base;
                    continue;
                }
                if !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) { return None; }
                let key = expr_key(c, cfg, base, 0);
                return (root_kind(key) == SC_ROOT_LOCAL && key == root_only(key)
                    && !st.is_addressed(key) && write::local_copy(cfg, key)).then_some(key);
            }
            _ => return None,
        }
    }
    None
}

// The copied slot is still checked. Only skip its backing when the exact
// formal reads scalar projections and no operand can mutate during evaluation.
pub(super) fn scalar_copy(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, op: ScfgOp,
    arg: super::super::super::args::ActualArg,
) -> bool {
    let ty = c.ty_of(arg.expr);
    if !matches!(c.types.get(ty), Ty::Struct(_) | Ty::Str) || st.saturated
        || !matches!(c.expr_res.get(&arg.expr), Some(ExprRes::Local(_))) || facts.owns(ty) || facts.moves(ty) {
        return false;
    }
    let Some(i) = arg.param else { return false };
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(ExprId(op.origin_expr)).0 else { return false };
    let id = match c.expr_res.get(callee) {
        Some(ExprRes::Fn(fid)) if op.place == SC_NO => *fid,
        Some(ExprRes::MethodCall { func, .. }) if op.place != SC_NO => {
            let Some(recv) = call::receiver(c, op) else { return false };
            if !matches!(arena.get_expr(recv).0, Expr::Ident(_))
                || !matches!(c.expr_res.get(&recv), Some(ExprRes::Local(_))) { return false; }
            *func
        }
        _ => return false,
    };
    if !sum.scalar_projections.scalar_projection_only(id, i) { return false; }
    let key = expr_key(c, cfg, arg.expr, 0);
    if root_kind(key) != SC_ROOT_LOCAL || key != root_only(key) || st.is_addressed(key)
        || !write::local_copy(cfg, key) { return false; }
    let sig = &c.fns[id.0 as usize];
    let cs = sum.fns[id.0 as usize];
    // Keep the full formal index for a wide signature. The positional
    // masks alone collapse all of its high slots onto the same bit.
    if !sum.converged || sum.indexed_stores != sum.stores.len() || cs.ret_all || cs.glob_all
        || cs.ret_a | cs.ret_b | cs.glob_p | cs.glob_mut | cs.close_borrow | cs.must_close != 0
        || sig.has_trust || sig.has_arena_trust || sum.must_close(id.0, (i + 1) as u32)
        || !super::super::super::summary::call_store_edges(c, sum, op.origin_expr).is_empty()
        || sig.recv.is_some() != (op.place != SC_NO) || sig.recv_enum.is_some()
        || sig.params.get(i).is_none_or(|p| p.1 != ty)
        // A checked call with every argument supplied evaluates no defaults.
        || sig.params.len() != args.len() || args.len() != op.target as usize
        || sum.slot_facts(cs, i + 1) != Default::default() {
        return false;
    }
    // Saved pointers and returned receivers can hold an address through
    // a temporary. Require stable inputs beside an output or computation.
    let computed = args.iter().any(|a| matches!(arena.get_expr(a.value).0,
        Expr::AddrOf(_) | Expr::Binary { .. } | Expr::Index { .. }));
    if computed && (op.place != SC_NO || cfg.ops.iter().any(|o| {
        o.kind == SC_BORROW && o.origin_expr != SC_NO
            && matches!(root_kind(root_key(cfg, o.place)), SC_ROOT_TEMP | u8::MAX)
            && matches!(arena.get_expr(ExprId(o.origin_expr)).0, Expr::AddrOf(_))
    })) { return false; }
    let allow_pointer = !computed && matches!(c.types.get(ty), Ty::Struct(_));
    let constant = |id| matches!(c.expr_res.get(&id), Some(ExprRes::Const(_) | ExprRes::FloatConst(_)
        | ExprRes::TypeSize(_) | ExprRes::TypeAlign(_))) && is_scalar_ty(c, c.ty_of(id));
    args.iter().all(|a| match arena.get_expr(a.value).0 {
        // A module or type name has no value to evaluate before the call.
        Expr::Field { base, .. } if constant(a.value) =>
            matches!(arena.get_expr(*base).0, Expr::Ident(_)) && !c.expr_res.contains_key(base),
        Expr::Ident(_) => {
            if !matches!(c.expr_res.get(&a.value), Some(ExprRes::Local(_))) { return constant(a.value); }
            let ty = c.ty_of(a.value);
            if !computed || !facts.escape(ty) && !facts.owns(ty) { return true; }
            let source = expr_key(c, cfg, a.value, 0);
            if source == key || copy::incoming_parameter(c, cfg, st, a.value, source) { return true; }
            // A borrow of a field through a pointer need not expose the pointer slot.
            let slot = (source & 0x00ff_ffff) as usize;
            st.is_addressed(source) && matches!(c.types.struct_id_of(ty), Some((_, true)))
                && source == root_only(source) && slot != 0 && cfg.function(c).is_some_and(|f| slot <= f.params.len())
                && storage::stable_parameter(cfg, source)
                && !st.deps.iter().any(|d| root_only(d.place) == source)
        }
        Expr::Field { .. } | Expr::Index { .. } => copy_projection(c, cfg, st, facts, a.value, key, allow_pointer),
        Expr::AddrOf(_) => {
            let pair = args.len() == 2 && !cs.is_arena && matches!(c.types.get(ty), Ty::Struct(_));
            scalar_output(c, cfg, st, a.value, key, pair)
        }
        Expr::Binary { .. } => copy_value(c, a.value, 0, false),
        Expr::Int(_) | Expr::Bool(_) | Expr::Float(_) | Expr::Char(_) | Expr::Str(_) => true,
        _ => false,
    }) && !st.deps.iter().any(|d| root_only(d.place) == key && d.kind >= TABLE)
}
