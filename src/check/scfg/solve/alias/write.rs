//! Storage affected while evaluating an operand of a call or literal.
use super::*;

mod local;
pub(super) use local::{direct_reallocation, inline_slot, local_copy};

pub(super) const STRING: u8 = 1;
pub(super) const BYTE: u8 = 2;
pub(super) const EXTERNAL: u8 = 4;
const OWNED: u8 = 8;

// Disjoint owners can share immutable string bytes. A write to an actual
// byte buffer can still invalidate one of those strings. Other descriptors
// may refer to arbitrary storage, including a sibling field.
pub(super) fn storage(c: &Checked, ty: crate::types::TyId) -> u8 {
    StorageScan::new().bits(c, ty)
}

pub(super) struct StorageScan {
    types: [crate::types::TyId; 128],
    len: usize,
}

impl StorageScan {
    pub(super) fn new() -> Self {
        Self { types: [crate::types::TyId(0); 128], len: 0 }
    }

    // Within one query, each reachable type contributes its storage flags once.
    pub(super) fn bits(&mut self, c: &Checked, ty: crate::types::TyId) -> u8 {
        if ty == c.types.u8_ { return BYTE; }
        if is_scalar_ty(c, ty) || matches!(c.types.get(ty), Ty::FnPtr { .. }) { return 0; }
        let vector = c.vec_buf_elem(ty).filter(|v| !v.1);
        if let Some((_, _, elem)) = vector && is_scalar_ty(c, elem) {
            return OWNED | if elem == c.types.u8_ { BYTE } else { 0 };
        }
        // Check membership before the limit so a duplicate at capacity adds no work.
        if self.types[..self.len].contains(&ty) { return 0; }
        if self.len == self.types.len() { return EXTERNAL; }
        self.types[self.len] = ty;
        self.len += 1;
        if let Some((_, _, elem)) = vector {
            return OWNED | self.bits(c, elem);
        }
        match c.types.get(ty) {
            Ty::Str => STRING,
            Ty::Array { len: 0, .. } => 0,
            Ty::Array { inner, .. } | Ty::Opt(inner) => self.bits(c, *inner),
            Ty::Struct(sid) => {
                let info = &c.types.structs[sid.0 as usize];
                if crate::check::safety_util::std_short_name(&c.program.modules, info.module) == Some("map") {
                    match info.name.as_str() {
                        "StrMap" => return OWNED | STRING,
                        "U64Map" => return OWNED,
                        _ => {}
                    }
                    if let Some((_, name, args)) = &info.generic_origin && name == "Map"
                        && let [k, v] = args.as_slice() && is_scalar_ty(c, *k) && is_scalar_ty(c, *v)
                    {
                        return OWNED | if *k == c.types.u8_ || *v == c.types.u8_ { BYTE } else { 0 };
                    }
                }
                info.fields.iter().fold(0, |bits, f| bits | self.bits(c, f.ty))
            }
            Ty::Enum(eid) => c.types.enums[eid.0 as usize].variants.iter().flat_map(|v| &v.fields)
                .fold(0, |bits, (_, ty, _)| bits | self.bits(c, *ty)),
            _ => EXTERNAL,
        }
    }
}

// An older copy of a text record can carry only shared bytes when the
// input's sole address was just taken for this call in a returning block.
// Check every use. Merged dependencies can lose their address flag.
fn text_param(c: &Checked, cfg: &Scfg, st: &State, d: Dep) -> bool {
    let key = d.target;
    if st.saturated || key != root_only(key) || root_kind(key) != SC_ROOT_PARAM || st.current_op < 2
        || d.kind != 0 || d.address || d.conditional || d.epoch || d.carried || d.storage.is_some() { return false; }
    let end = st.current_op as usize;
    let [addr, call] = &cfg.ops[end - 2..end] else { return false };
    if addr.kind != SC_BORROW || addr.block != call.block || place_key(cfg, addr.place) != key
        || root_kind(root_key(cfg, addr.dst)) != SC_ROOT_TEMP { return false; }
    let Some(i) = (key as usize & 0x00ff_ffff).checked_sub(1) else { return false };
    let Some(p) = cfg.function(c).and_then(|f| f.params.get(i)) else { return false };
    let Ty::Struct(sid) = c.types.get(p.1) else { return false };
    let mut text = false;
    for f in &c.types.structs[sid.0 as usize].fields {
        if f.ty == c.types.str_ { text = true; }
        else if !is_scalar_ty(c, f.ty) { return false; }
    }
    if !text { return false; }
    let Some(exit) = cfg.ops.get(cfg.blocks[call.block as usize].terminator_op as usize) else { return false };
    if exit.kind != SC_EXIT || exit.subkind != SC_RETURN { return false; }
    for (j, o) in cfg.ops.iter().enumerate() {
        if root_key(cfg, o.dst) == key || o.kind == SC_SWAP && root_key(cfg, o.src) == key { return false; }
        if j + 2 != end && matches!(o.kind, SC_CALL | SC_BORROW | SC_SWAP)
            && root_key(cfg, o.place) == key { return false; }
    }
    true
}

// Intermediate pointers select records. Only the field at the end
// of the path determines whether a loan can write its backing.
pub(super) fn field_storage(
    c: &Checked, cfg: &Scfg, st: &State, sid: crate::types::StructId, owner: u64, d: Dep, bytes: bool,
) -> u8 {
    let place = d.place;
    if owner == u64::MAX || root_only(place) != root_only(owner) { return 0; }
    let tag = field_tag(place);
    if (place | owner) & (1 << 52) != 0 { return if tag != 0 { EXTERNAL } else { 0 }; }
    let mut parent = field_tag(owner);
    let mut record = sid;
    let mut indirect = false;
    while tag > parent {
        let mut child = tag;
        while parent_tag(child) > parent { child = parent_tag(child); }
        if parent_tag(child) != parent { return 0; }
        let fields = &c.types.structs[record.0 as usize].fields;
        let Some(f) = fields.get(last_field(child) as usize) else { return EXTERNAL };
        if child == tag {
            if matches!(c.types.get(f.ty), Ty::Ptr { .. }) && text_param(c, cfg, st, d) { return STRING; }
            let read = indirect || bytes && f.ty == c.types.str_ || scalar_backing(c, cfg, d.target);
            return storage(c, f.ty) & if read { STRING | EXTERNAL } else { EXTERNAL };
        }
        let Some((next, ptr)) = c.types.struct_id_of(f.ty) else { return EXTERNAL };
        indirect |= ptr;
        record = next;
        parent = child;
    }
    0
}

// A direct slot replacement does not write through the previous value.
pub(super) fn record_store(c: &Checked, facts: &Facts, call: ExprId, pi: Option<usize>) -> bool {
    use crate::ast::{AssignOp, Stmt};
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
    let Stmt::Assign { target, value, op: AssignOp::Set } = *arena.get_stmt(body[0]).0 else { return false };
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

// Only dependencies for pointer-free storage can share the array root without
// hiding a nested pointee alias. Deeper edges remain conservative in the caller.
pub(super) fn direct_slot_dep(c: &Checked, eid: ExprId, d: &Dep) -> bool {
    let Expr::AddrOf(inner) = *c.program.arena.get_expr(eid).0 else {
        return false;
    };
    d.kind == 1 && storage(c, c.ty_of(inner)) & !BYTE == 0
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
// Strings in inline rows can borrow bytes or words from the receiver.
// Pointers and slices can also reach other fields.
pub(super) fn receiver_fields(c: &Checked, sig: &crate::check::FnSig, fields: u64) -> u64 {
    if fields == 0 || fields & (1 << 63) != 0 || sig.recv_enum.is_some() {
        return 0;
    }
    let Some(receiver) = sig.recv.and_then(|sid| c.types.structs.get(sid.0 as usize)) else {
        return 0;
    };
    let mut text_write = false;
    let mut written = fields;
    while written != 0 {
        let Some(f) = receiver.fields.get(written.trailing_zeros() as usize) else { return 0 };
        text_write |= f.ty == c.types.u8_ || f.ty == c.types.u32_;
        written &= written - 1;
    }
    for (i, f) in receiver.fields.iter().enumerate() {
        if is_scalar_ty(c, f.ty) { continue; }
        if i >= 63 || fields & (1 << i) != 0 || sig.has_trust || sig.has_arena_trust
            || (sig.declared_effects.0 | sig.inferred_effects.0)
                & (crate::types::Effects::MEM.0 | crate::types::Effects::STATE.0) != 0 { return 0; }
        if matches!(c.types.get(f.ty), Ty::Array { .. }) {
            let bits = storage(c, f.ty);
            if bits == 0 || (!text_write && bits == STRING) { continue; }
            return 0;
        }
        let Some((_, false, elem)) = c.vec_buf_elem(f.ty) else { return 0 };
        if !is_scalar_ty(c, elem) { return 0; }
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
            let full = (cs.mut_p | cs.close_p | cs.reset_p) & 1 != 0;
            let mutates_receiver = full || cs.scalar_mut & 1 != 0;
            let fields = if full || cs.has_defer { 0 } else {
                call_sig(c, *callee).map_or(0, |sig| receiver_fields(c, sig, cs.scalar_self_fmask))
            };
            if implicit_receiver(c, *callee) && !cs.is_arena && mutates_receiver {
                record(&mut out.writes, (SC_ROOT_PARAM as u64) << 56, fields);
            }
            if let Expr::Field { base, .. } = c.program.arena.get_expr(*callee).0 {
                nested_mutations(c, cfg, st, sum, *base, out, depth + 1);
                if !cs.is_arena && (cs.ret_a & 1 == 0 || cs.ret_b & 1 != 0) && mutates_receiver {
                    argument(c, cfg, st, *base, full, fields, &mut out.writes);
                }
            }
            for (i, arg) in actual_args(c, eid.0).enumerate() {
                nested_mutations(c, cfg, st, sum, arg.expr, out, depth + 1);
                let pi = arg.param.unwrap_or(i);
                let slot = sum.slot_facts(cs, pi + 1);
                // An indexed scalar passed by value cannot replace its source.
                if is_scalar_ty(c, c.ty_of(arg.expr))
                    && matches!(c.program.arena.get_expr(arg.expr).0, Expr::Index { .. }) {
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
