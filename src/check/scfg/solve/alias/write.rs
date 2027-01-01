//! Storage affected while evaluating an operand of a call or literal.
use super::*;

mod local;
pub(super) use local::{direct_reallocation, inline_slot, local_copy};

pub(super) const STRING: u8 = 1;
pub(super) const BYTE: u8 = 2;
pub(super) const EXTERNAL: u8 = 4;
const OWNED: u8 = 8;

pub(super) fn byte_backing(c: &Checked, ty: crate::types::TyId) -> bool {
    ty == c.types.u8_ || ty == c.types.u32_
}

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
        if byte_backing(c, ty) { return BYTE; }
        if is_scalar_ty(c, ty) || matches!(c.types.get(ty), Ty::FnPtr { .. }) { return 0; }
        let vector = c.vec_buf_elem(ty).filter(|v| !v.1);
        if let Some((_, _, elem)) = vector && is_scalar_ty(c, elem) {
            return OWNED | if byte_backing(c, elem) { BYTE } else { 0 };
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
                        return OWNED | if byte_backing(c, *k) || byte_backing(c, *v) { BYTE } else { 0 };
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

mod store;
pub(super) use store::record_store;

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

use crate::ast::{Arena, Stmt, StmtId, visit::Visit};

pub(super) enum Pending { Expr(ExprId), Stmt(StmtId) }

struct OperandWalk<'a, 'b> {
    c: &'a Checked,
    cfg: &'b Scfg,
    st: &'b State,
    sum: &'b Summary,
    out: &'b mut Effects,
    locals: Vec<&'a str>,
    depth: u8,
}

impl<'a> Visit<'a> for OperandWalk<'a, '_> {
    fn arena(&self) -> &'a Arena { &self.c.program.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}
    fn bind_typed(&mut self, _: &'a str, _: Option<&'a crate::ast::TypeExpr>) {}

    fn block(&mut self, body: &[StmtId]) {
        self.out.pending.extend(body.iter().rev().copied().map(Pending::Stmt));
    }

    fn expr(&mut self, eid: ExprId) {
        if self.depth >= 16 {
            self.out.pending.push(Pending::Expr(eid));
            return;
        }
        let (c, cfg, st, sum) = (self.c, self.cfg, self.st, self.sum);
        let expr = self.arena().get_expr(eid).0;
        if self.out.indexed && let Expr::Index { base, .. } | Expr::Slice { base, .. } = expr {
            self.out.read(c, cfg, st, eid, *base);
        }
        self.depth += 1;
        if let Expr::Call { callee, .. } = expr {
            // An earlier slot write cannot suppress a whole backing write.
            let write = |out: &mut Effects, id, full, fields| {
                let fresh = full && !out.writes.is_empty();
                let keys = if fresh { &mut out.reads } else { &mut out.writes };
                argument(c, cfg, st, id, full, fields, keys);
                if fresh { out.writes.append(&mut out.reads); }
            };
            let cs = call_summary(c, sum, eid.0);
            let full = (cs.mut_p | cs.close_p | cs.reset_p) & 1 != 0;
            let mutates_receiver = full || cs.scalar_mut & 1 != 0;
            let fields = if full || cs.has_defer { 0 } else {
                call_sig(c, *callee).map_or(0, |sig| receiver_fields(c, sig, cs.scalar_self_fmask))
            };
            if implicit_receiver(c, *callee) && !cs.is_arena && mutates_receiver {
                record(&mut self.out.writes, (SC_ROOT_PARAM as u64) << 56, fields);
            }
            let target = self.arena().get_expr(*callee).0;
            if !matches!(target, Expr::Ident(_)) { self.expr(*callee); }
            if let Expr::Field { base, .. } = target
                && !cs.is_arena && mutates_receiver && (cs.ret_a & 1 == 0 || cs.ret_b & 1 != 0) {
                write(self.out, *base, full, fields);
            }
            for (i, arg) in actual_args(c, eid.0).enumerate() {
                self.expr(arg.expr);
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
                    let start = self.out.writes.len();
                    write(self.out, arg.expr, full, 0);
                    self.out.address(c, cfg, arg.expr, start);
                }
            }
            for gi in 0..63 {
                if cs.glob_mut & (1 << gi) != 0 {
                    self.out.writes.push((SC_ROOT_GLOBAL as u64) << 56 | gi);
                }
            }
        } else if !matches!(expr, Expr::Lambda { .. }) {
            self.children(expr);
        }
        self.depth -= 1;
    }
}

pub(super) fn nested_mutations(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, eid: ExprId, out: &mut Effects, depth: u8,
) {
    let mut walk = OperandWalk { c, cfg, st, sum, out, locals: Vec::new(), depth };
    walk.expr(eid);
    // Finish all deeper subtrees before merging this operand with any other.
    while let Some(next) = walk.out.pending.pop() {
        walk.depth = 0;
        match next {
            Pending::Expr(id) => walk.expr(id),
            Pending::Stmt(id) => {
                if let Stmt::Assign { target, .. } | Stmt::IncDec { target, .. } = walk.arena().get_stmt(id).0 {
                    record_target(c, cfg, st, *target, &mut walk.out.writes);
                }
                walk.walk_block(&[id]);
            }
        }
    }
}
