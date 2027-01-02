//! Writes to globals and closes through borrowed fields during cleanup.
pub(super) mod replacement;
use super::*;
use crate::check::fx::FxMap;
use crate::types::{FnId, TyId};

#[derive(Default)]
pub(in crate::check::scfg) struct Cleanup {
    methods: FxMap<(bool, u32), FnId>,
    calls: FxMap<u32, Vec<FnId>>,
    active: Vec<bool>,
}

impl Cleanup {
    pub(in crate::check::scfg) fn new(c: &Checked) -> Self {
        let mut table = Self::default();
        for f in &c.fns {
            if !super::super::summary::is_close(f) { continue; }
            if let Some(r) = f.recv { table.methods.insert((false, r.0), f.id); }
            if let Some(r) = f.recv_enum { table.methods.insert((true, r.0), f.id); }
        }
        let plans = &c.drops.implicit;
        if plans.owners.is_empty() && plans.discard_calls.is_empty() { return table; }
        table.active.resize(c.fns.len(), false);
        let owners = plans.owners.iter().filter_map(|o| Some((o.caller, o.method?)));
        for (caller, method) in owners.chain(plans.discard_calls.iter().copied()) {
            table.active[caller.0 as usize] = true;
            if c.globals.is_empty() { continue; }
            let row = table.calls.entry(caller.0).or_default();
            if !row.contains(&method) { row.push(method); }
        }
        table
    }

    pub(super) fn has_drops(&self, id: FnId) -> bool {
        self.active.get(id.0 as usize).copied().unwrap_or(false)
    }

    pub(in crate::check::scfg) fn effects(&self, sum: &Summary, id: u32) -> Option<u64> {
        Some(self.calls.get(&id)?.iter().fold(0, |mask, f| mask | sum.fns[f.0 as usize].glob_mut))
    }

    pub(in crate::check::scfg) fn method(&self, c: &Checked, ty: TyId) -> Option<FnId> {
        c.drops.call(ty).or_else(|| self.methods.get(&match *c.types.get(ty) {
            Ty::Struct(s) => (false, s.0),
            Ty::Enum(e) => (true, e.0),
            _ => return None,
        }).copied())
    }
}

// The reset index on each loan preserves the first write, even after a join.
pub(super) fn writes(st: &mut State, mask: u64) {
    if mask == 0 { return; }
    if !st.splits.is_empty() || !st.split_pairs.is_empty() { st.kill_global_splits(mask); }
    for d in &mut st.deps {
        if d.generation == 0 && d.kind != 3 && matches(mask, d.target) { d.invalidate(st.current_op); }
    }
}

pub(super) fn matches(mask: u64, key: u64) -> bool {
    root_kind(key) == SC_ROOT_GLOBAL && mask & slot_bit((key & 0x00ff_ffff) as usize) != 0
}

impl State {
    pub(super) fn vacate(&mut self, key: u64) {
        if key != u64::MAX && !has(&self.vacant, key) { self.vacant.push(key); }
    }
}

// Only a field closed by the method transfers a close to its pointee.
pub(super) fn targets(cfg: &Scfg, st: &State, key: u64, mut fields: u64, targets: &mut Vec<u64>) -> Option<u64> {
    let mut conflict = None;
    while fields != 0 {
        let field = fields.trailing_zeros();
        fields &= fields - 1;
        let place = if field == 63 { key } else { compose_field(key, field.into()) };
        for d in st.source_deps(place) {
            if !d.closes_target() || d.storage.is_some() || targets.contains(&d.target) { continue; }
            let owner = root_only(d.target);
            if owner == root_only(key) { continue; }
            if st.trust == 0 && root_kind(owner) == SC_ROOT_LOCAL && !has(&st.vacant, owner)
                && cfg.ops.iter().any(|o| o.kind == SC_DROP && o.subkind == 0 && root_key(cfg, o.place) == owner) {
                // This owner still has an independent cleanup. Reject the close at its source.
                conflict.get_or_insert(owner);
            } else { targets.push(d.target); }
        }
    }
    conflict
}

pub(super) fn explicit(c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, op: ScfgOp) -> u64 {
    let effects = call_summary(c, sum, op.origin_expr);
    writes(st, effects.glob_mut);
    // A projected close leaves the enclosing slot live.
    if let Some(place) = cfg.places.get(op.place as usize)
        && place.projection_len == 0 && matches!(place.root_kind, SC_ROOT_LOCAL | SC_ROOT_PARAM) {
        st.vacate(root_key(cfg, op.place));
    }
    effects.close_borrow
}

pub(super) const DIAG_REPLACE: u8 = 45;

// A named replacement needs either a closed parameter or a fresh address
// of storage owned by this frame. A pointer copy carries no drop slot.
fn replacement_slot(c: &Checked, cfg: &Scfg, st: &State, mut key: u64, ty: TyId) -> bool {
    let mut end = st.current_op.saturating_sub(1) as usize;
    let closed = root_kind(key) == SC_ROOT_PARAM && has(&st.vacant, key);
    loop {
        if !closed && (root_kind(key) != SC_ROOT_LOCAL || event(&st.closed, key).is_some()) { return false; }
        let mut binding = None;
        let mut later = false;
        for (i, op) in cfg.ops.iter().enumerate() {
            if i >= end && cfg.ops[end].block == cfg.entry { break; }
            // A later rebind matters only if a loop carries it back past this store
            // without executing the pointer initializer again.
            if later && op.kind == SC_EXIT && op.subkind == SC_BRANCH && op.target == op.target2
                && let Some(b) = cfg.blocks.get(op.target as usize)
                && (b.terminator_op as usize) < end && binding.is_none_or(|(at, _)| at <= b.terminator_op as usize) {
                return false;
            }
            let swap = op.kind == SC_SWAP && (root_key(cfg, op.src) == key || root_key(cfg, op.place) == key);
            let exposed = replacement::exposed(cfg, *op, key);
            if !swap && !exposed && (root_key(cfg, op.dst) != key || cfg.places[op.dst as usize].projection_len != 0) { continue; }
            if i >= end { later = true; continue; }
            if swap || exposed { return false; }
            if closed || binding.is_some() || i == 0 || !matches!(op.kind, SC_ASSIGN | SC_COPY | SC_MOVE) { return false; }
            let addr = cfg.ops[i - 1];
            if addr.kind != SC_BORROW || addr.dst != op.src || addr.origin_expr != op.origin_expr
                || !matches!(c.program.arena.exprs.get(addr.origin_expr as usize), Some((Expr::AddrOf(_), _))) { return false; }
            binding = Some((i - 1, addr.place));
        }
        let Some((before, pid)) = binding else { return closed };
        let Some(p) = cfg.places.get(pid as usize) else { return false };
        if p.root_kind != SC_ROOT_LOCAL && !(p.root_kind == SC_ROOT_PARAM && p.root != 0
            && cfg.function(c).is_some_and(|f| p.root as usize <= f.params.len())) { return false; }
        // A fixed array owns its elements. A slice only describes borrowed storage.
        let mut indirect = false;
        for i in 0..p.projection_len {
            let pr = cfg.projections[(p.projection_start + i) as usize];
            match c.program.arena.get_expr(ExprId(pr.origin_expr)).0 {
                Expr::Index { base, .. } if matches!(c.types.get(c.ty_of(*base)), Ty::Array { .. }) => {}
                Expr::Deref(_) if i == 0 => indirect = true,
                Expr::Field { base, .. } => {
                    let mut ty = c.ty_of(*base);
                    if i == 0 && let Ty::Ptr { inner, .. } = *c.types.get(ty) { indirect = true; ty = inner; }
                    if !matches!(c.types.get(ty), Ty::Struct(s) if !c.types.structs[s.0 as usize].packed) { return false; }
                }
                _ => return false,
            }
        }
        if !indirect {
            let target = place_key(cfg, pid);
            return c.types.layout(ty).size != 0 || (has(&st.vacant, target) && event(&st.closed, target).is_none());
        }
        // Resolve the previous pointer at the point where its address was used.
        key = root_key(cfg, pid);
        end = before;
    }
}

// A pointer expression can carry the address of an owner without proving
// a drop slot. Expire views of every possible destination before the move.
fn indirect_store(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, out: Option<&mut Vec<Diag>>) {
    if !single_deref(cfg, op.dst) {
        if st.trust == 0 && let Some(out) = out { replacement::check(c, cfg, st, op, out); }
        return;
    }
    let root = root_key(cfg, op.dst);
    let temp = root_kind(root) == SC_ROOT_TEMP;
    if st.trust == 0 && let Some(out) = out
        && (temp || !replacement_slot(c, cfg, st, root, TyId(op.target))) {
        let origin = event(&st.closed, root).map_or(op.span, |i| st.closed[i].span);
        emit(out, diag(DIAG_REPLACE, cfg, root, op.span, origin, op.span));
    }
    if !temp { return; }
    for i in 0..st.deps.len() {
        let d = st.deps[i];
        if d.place == root && d.physical() {
            st.inval_except(d.target, root, op.span, false);
            st.kill_splits(d.target);
        }
    }
}

// A structural cleanup visits inline owners. An explicit close method can
// inspect any field, including a borrowed pointer.
fn drops_field(c: &Checked, facts: &Facts, ty: TyId, path: u64) -> bool {
    owning_field(c, facts, ty, path, None)
}

fn owning_field(c: &Checked, facts: &Facts, mut ty: TyId, path: u64, store: Option<TyId>) -> bool {
    use super::super::EXPLICIT_CLOSE;
    if !facts.owns(ty) { return false; }
    if path & (1 << 52) != 0 { return true; }
    let mut tag = field_tag(path);
    let mut fields = [0; 6];
    let mut n = 0;
    while tag != 0 {
        if n == fields.len() { return true; }
        fields[n] = last_field(tag);
        tag = parent_tag(tag);
        n += 1;
    }
    for &i in fields[..n].iter().rev() {
        let Ty::Struct(s) = *c.types.get(ty) else { return facts.owns(ty) };
        if store.is_none() && facts.flags[ty.0 as usize] & EXPLICIT_CLOSE != 0 { return true; }
        let Some(field) = c.types.structs[s.0 as usize].fields.get(i as usize) else { return true };
        ty = field.ty;
    }
    // A pointer loaded from a field can depend on the whole record without replacing it.
    if let Some(value) = store
        && ty != value && !matches!(*c.types.get(ty), Ty::Array { inner, .. } if inner == value)
    {
        return false;
    }
    facts.owns(ty)
}

// A predicate has already reported this pending result. Cleanup can still invalidate it at a new site.
pub(super) fn result_read(cfg: &Scfg, st: &State, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) {
    let n = out.len();
    check_read(cfg, st, op.src, op.span, emit_it, out);
    if n == 0 || out.len() != n + 1 { return; }
    let d = &out[n];
    if matches!(d.kind, DIAG_CLOSED | DIAG_MOVED) && out[..n].iter().any(|old| {
        old.kind == d.kind && old.place == d.place && old.invalidation == d.invalidation
            && cfg.ops.iter().any(|r| r.kind == SC_COPY && r.subkind == SC_COPY_RESULT
                && r.src == op.src && r.span == old.primary)
    }) {
        out.pop();
    }
}

pub(super) fn contract_input(c: &Checked, facts: &Facts, cfg: &Scfg, key: u64, span: ScfgSpan, out: &mut Vec<Diag>) {
    contract_slot(c, facts, cfg, key, None, span, out);
}

fn contract_slot(
    c: &Checked, facts: &Facts, cfg: &Scfg, key: u64, store: Option<TyId>, span: ScfgSpan, out: &mut Vec<Diag>,
) {
    let root = root_only(key);
    let Some(&(_, ty)) = cfg.contract_inputs.iter().find(|&&(k, _)| k == root) else { return };
    if (key != root || store.is_some()) && !owning_field(c, facts, ty, key, store) { return; }
    let kind = if root_kind(root) == SC_ROOT_PARAM { DIAG_CONTRACT_PARAM } else { DIAG_CONTRACT_LOCAL };
    emit(out, diag(kind, cfg, root, span, ScfgSpan::default(), ScfgSpan::default()));
}

pub(super) fn contract_move(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, out: &mut Vec<Diag>) {
    if cfg.contract_inputs.is_empty() { return; }
    if op.kind == SC_SWAP {
        for pid in [op.src, op.place] { contract_store(c, cfg, st, facts, pid, op.span, out); }
        return;
    }
    contract_input(c, facts, cfg, place_key(cfg, op.src), op.span, out);
    // A requirement can replace an input before the body takes ownership.
    if op.in_postcondition { contract_store(c, cfg, st, facts, op.dst, op.span, out); }
}

fn contract_store(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, pid: u32, span: ScfgSpan, out: &mut Vec<Diag>,
) {
    let Some(place) = cfg.places.get(pid as usize) else { return };
    if place.projection_len == 0 {
        contract_input(c, facts, cfg, place_key(cfg, pid), span, out);
        return;
    }
    for (owner, _) in storage::references(c, cfg, st, pid) {
        contract_input(c, facts, cfg, owner, span, out);
    }
    if let Some((keys, first, store)) = assign::contract_selection(c, cfg, &st.deps, pid) {
        for &key in &keys[first..] { contract_slot(c, facts, cfg, key, store, span, out); }
    }
}

// Follow the first cleanup invoked at each structural boundary.
fn generated_field(c: &Checked, mut ty: TyId, mut tag: u64) -> bool {
    let mut fields = [0; 6];
    let mut n = 0;
    while tag != 0 {
        if n == fields.len() { return false; }
        fields[n] = last_field(tag);
        tag = parent_tag(tag);
        n += 1;
    }
    for &i in fields[..n].iter().rev() {
        let Ty::Struct(s) = *c.types.get(ty) else { return false };
        if c.drops.call(ty).is_none_or(|fid| c.drops.helpers.get(&fid) != Some(&ty)) { return false; }
        let fields = &c.types.structs[s.0 as usize].fields;
        let Some(field) = fields.get(i as usize) else { return false };
        if fields[i as usize + 1..].iter().any(|f| c.drops.call(f.ty).is_some()) { return false; }
        ty = field.ty;
    }
    c.drops.call(ty).is_some()
}

pub(super) fn generated_partial(
    c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, key: u64, subject: ExprId, loaded: &[u64],
) -> Option<ScfgSpan> {
    use crate::check::Builtin;
    let root = root_only(key);
    if loaded != [root] || root_kind(root) != SC_ROOT_PARAM || key == root || key & (1 << 52) != 0
        || event(&st.closed, key).is_some() { return None; }
    let Expr::AddrOf(field) = *c.program.arena.get_expr(subject).0 else { return None };
    let Some(ExprRes::Builtin(Builtin::DropVal(Some(fid)))) = c.expr_res.get(&ExprId(op.origin_expr))
        else { return None };
    let ty = c.ty_of(field);
    if c.drops.helpers.get(fid) != Some(&ty) { return None; }
    // A write, call or edge can replace the prior value. Skip only reads of the argument.
    let prior = cfg.ops.get(..st.current_op.checked_sub(1)? as usize)?.iter().rev()
        .take_while(|o| o.block == op.block).take(128)
        .find(|o| {
            let addressed = o.kind == SC_BORROW && o.flags == 1 && o.origin_expr == subject.0
                && place_key(cfg, o.place) == key;
            !(matches!(o.kind, SC_COPY | SC_BORROW) && (o.flags == 0 || addressed)
                && root_kind(root_key(cfg, o.dst)) == SC_ROOT_TEMP)
        })?;
    if prior.kind != SC_CLOSE || prior.flags != 0 || st.saturated { return None; }
    let p = cfg.places.get(prior.place as usize)?;
    let last = cfg.projections.get((p.projection_start + p.projection_len.checked_sub(1)?) as usize)?;
    let leaf = c.ty_of(ExprId(last.origin_expr));
    if last.kind != SC_PROJ_FIELD || !matches!(c.types.get(leaf), Ty::Struct(_) | Ty::Enum(_)) { return None; }
    // A close event can record each possible owner. The intervening reads leave the prior binding intact.
    let (keys, first, definite) = assign::selection(c, cfg, &st.deps, prior.place, true, false)?;
    let &[child] = keys.get(first..)? else { return None };
    if first == 0 || !(definite || first == 1 && keys[0] == root && child == place_key(cfg, prior.place)) {
        return None;
    }
    let e = st.closed[event(&st.closed, child)?];
    let path = copy_dep_place(child, 0, key)?;
    (e.span == prior.span && path != 0 && path & (1 << 52) == 0 && generated_field(c, ty, field_tag(path))
        && storage::stable_parameter(cfg, root)).then_some(e.span)
}

fn binding(cfg: &Scfg, key: u64, fallback: ScfgSpan) -> ScfgSpan {
    cfg.ops.iter().find(|o| matches!(o.kind, SC_UNINIT | SC_MOVE) && place_key(cfg, o.dst) == key)
        .map_or(fallback, |o| o.span)
}

pub(super) fn local_owner_type(cfg: &Scfg, key: u64) -> Option<TyId> {
    if key != root_only(key) { return None; }
    cfg.ops.iter().find(|o| o.kind == SC_DROP && o.subkind == 0 && place_key(cfg, o.place) == key)
        .map(|o| TyId(o.target))
}

fn partial_ty(c: &Checked, cfg: &Scfg, op: ScfgOp, key: u64, source: bool) -> Option<TyId> {
    if op.kind == SC_MOVE && op.subkind == 1 && op.aux != SC_NO { return unpack_ty(c, op); }
    if !source { return (op.target != 0 && op.target != SC_NO).then_some(TyId(op.target)); }
    // A capture's expression type describes the closure, not its individual owners.
    local_owner_type(cfg, key).or_else(|| expr_ty(c, op.origin_expr))
}

fn move_site(cfg: &Scfg, op: ScfgOp, key: u64) -> ScfgSpan {
    cfg.ops.iter().find(|o| o.kind == SC_COPY && o.origin_expr == op.origin_expr && place_key(cfg, o.src) == key)
        .map_or(op.span, |o| o.span)
}

// A callee can close and restore the same slot. Its close effect alone
// does not prove that the slot is still empty when it returns.
fn confirmed(cfg: &Scfg, at: ScfgSpan) -> bool {
    cfg.ops.iter().any(|o| o.kind == SC_CLOSE && o.span == at)
}

pub(super) fn partial(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, out: &mut Vec<Diag>) {
    let result = op.kind == SC_COPY && op.subkind == SC_COPY_RESULT;
    if st.closed.is_empty() && st.partial_closed.is_empty() && (!result || st.moved.is_empty()) { return; }
    if op.kind == SC_DROP && op.subkind != 0 { return; }
    let moving = op.kind == SC_MOVE;
    let src = if moving { place_key(cfg, op.src) } else { u64::MAX };
    let dst = place_key(cfg, op.place);
    if moving && src == dst { return; }
    for key in [src, dst] {
        let root = root_only(key);
        if !matches!(root_kind(key), SC_ROOT_LOCAL | SC_ROOT_PARAM) { continue; }
        if has(&st.vacant, key) { continue; }
        if key == dst && moving && op.target == 0 && op.subkind != 1 { continue; }
        let affected = |e: &Event| {
            if e.key == key || field_tag(e.key) == 0 || root_only(e.key) != root { return None; }
            let path = copy_dep_place(e.key, 0, key)?;
            let ty = partial_ty(c, cfg, op, key, key == src)?;
            (drops_field(c, facts, ty, path) && (result || confirmed(cfg, e.span))).then_some(e.span)
        };
        if result && let Some(at) = st.moved.iter().find_map(affected) {
            if !out.iter().any(|d| d.kind == DIAG_MOVED && root_only(d.place) == root && d.invalidation == at) {
                emit(out, diag(DIAG_MOVED, cfg, key, op.span, ScfgSpan::default(), at));
            }
            return;
        }
        let field = st.closed.iter().find_map(affected);
        // Managed slots already check indexed storage in drop_value.
        let field = field.or_else(|| {
            if st.partial_closed.is_empty() || !moving && op.flags != 0 { return None; }
            storage::closed_target(st, key)
        });
        let Some(close) = field else { continue };
        // Unpacking reads each projection before consuming the tuple. Keep any field error at this unpack.
        let unpack = moving && op.subkind == 1 && op.aux == SC_NO;
        if (!moving || unpack) && out.iter().any(|d| matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE)
            && (!unpack || d.primary == op.span) && root_only(d.place) == root && d.invalidation == close) { continue; }
        let origin = binding(cfg, root, op.span);
        let (kind, site) = if result { (DIAG_CLOSED, op.span) }
            else if key == src { (DIAG_CLOSED, move_site(cfg, op, key)) }
            else { (DIAG_DBL_CLOSE, if key == root { origin } else { op.span }) };
        emit(out, diag(kind, cfg, key, site, origin, close));
    }
}

pub(super) fn apply(c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, facts: &Facts, op: ScfgOp, mut out: Option<&mut Vec<Diag>>) {
    if op.kind == SC_DROP && op.subkind == SC_DROP_ERROR {
        writes(st, sum.fns[op.aux as usize].glob_mut);
        return;
    }
    if st.trust == 0 && let Some(out) = out.as_deref_mut() { partial(c, cfg, st, facts, op, out); }
    if op.kind == SC_MOVE && op.target != 0 && op.target != SC_NO && facts.owns(TyId(op.target)) {
        indirect_store(c, cfg, st, op, out.as_deref_mut());
    }
    if c.globals.is_empty() && (out.is_none() || st.deps.is_empty()) { return; }
    let key = place_key(cfg, op.place);
    if op.target == 0 || op.target == SC_NO || (op.kind == SC_DROP && op.subkind == 1) { return; }
    if has(&st.vacant, key) || (op.kind == SC_MOVE && key == place_key(cfg, op.src)) { return; }
    let mut ty = TyId(op.target);
    while let Ty::Array { inner, len: 1.. } | Ty::Opt(inner) = *c.types.get(ty) { ty = inner; }
    let Some(f) = facts.cleanup.method(c, ty) else { return };
    let effects = sum.fns[f.0 as usize];
    if effects.close_borrow != 0 && st.trust == 0 && let Some(out) = out {
        let discard = op.kind == SC_MOVE && root_kind(root_key(cfg, op.dst)) == SC_ROOT_TEMP;
        let key = if discard { place_key(cfg, op.src) } else { key };
        if let Some(owner) = targets(cfg, st, key, effects.close_borrow, &mut Vec::new()) {
            let site = if op.kind == SC_DROP && op.subkind == 0 {
                binding(cfg, key, op.span)
            } else { cleanup_site(cfg, op) };
            emit(out, diag(DIAG_BORROW_CLEANUP, cfg, owner, site, ScfgSpan::default(), ScfgSpan::default()));
        }
    }
    writes(st, effects.glob_mut);
}

// Name the binding and the cleanup producer. The operation that flushes a
// pending temporary can belong to a later operand or a different statement.
fn cleanup_site(cfg: &Scfg, op: ScfgOp) -> ScfgSpan {
    if op.kind == SC_DROP && op.subkind == 2 {
        return cfg.ops.iter().find(|o| o.origin_expr == op.aux && o.dst == op.place).map_or(op.span, |o| o.span);
    }
    if op.kind == SC_MOVE && op.subkind == 0 {
        let key = place_key(cfg, op.dst);
        if root_kind(key) == SC_ROOT_TEMP {
            return cfg.ops.iter().find(|o| o.origin_expr == op.origin_expr && o.dst == op.src).map_or(op.span, |o| o.span);
        }
        if root_kind(key) == SC_ROOT_LOCAL && root_only(key) == key {
            return cfg.ops.iter().find(|o| o.kind == SC_MOVE && place_key(cfg, o.dst) == key).map_or(op.span, |o| o.span);
        }
    }
    op.span
}

pub(super) fn view(cfg: &Scfg, d: Dep, span: ScfgSpan, inv: ScfgSpan) -> Diag {
    if root_kind(d.target) != SC_ROOT_GLOBAL {
        return Diag { owner: d.target, ..diag(DIAG_VIEW_MUT, cfg, d.place, span, d.origin, inv) };
    }
    let mut at = d.origin;
    if let Some(borrow) = cfg.ops.iter().find(|o| o.kind == SC_BORROW && o.span == at)
        && let Some(local) = cfg.ops.iter().find(|o| o.kind == SC_ASSIGN && o.src == borrow.dst
            && root_kind(root_key(cfg, o.dst)) == SC_ROOT_LOCAL) { at = local.span; }
    let mutation = d.reset_op.checked_sub(1).and_then(|i| cfg.ops.get(i as usize)).map_or(inv, |o| cleanup_site(cfg, *o));
    Diag { owner: d.target, ..diag(DIAG_VIEW_MUT, cfg, root_only(d.target), span, at, mutation) }
}
