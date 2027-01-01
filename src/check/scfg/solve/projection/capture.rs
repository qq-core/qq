//! Dependencies retained by a closure at its creation site.
use super::*;

fn record_source(c: &Checked, cfg: &Scfg, st: &State, o: ScfgOp) -> Option<u64> {
    let src = place_key(cfg, o.src);
    if o.kind != SC_COPY || o.place == SC_NO || o.place == o.src { return Some(src); }
    if root_kind(src) != SC_ROOT_TEMP || src != root_only(src) { return None; }
    match c.program.arena.exprs.get(o.origin_expr as usize)?.0 {
        Expr::Deref(_) => assign::local_address(&st.deps, src),
        Expr::Field { base, .. } => {
            let ExprRes::FieldAccess(_, slot) = c.expr_res.get(&ExprId(o.origin_expr))? else {
                return None;
            };
            let base = match c.types.get(c.ty_of(base)) {
                Ty::Ptr { .. } => assign::local_address(&st.deps, src)?,
                Ty::Struct(_) => src,
                _ => return None,
            };
            Some(compose_field(base, *slot as u64))
        }
        _ => None,
    }
}

// A call cannot update an entry-block local through a copy of its value.
// Check the whole prefix for an address, including implicit receivers.
fn exposed(cfg: &Scfg, at: usize, key: u64) -> bool {
    if root_kind(key) != SC_ROOT_LOCAL || cfg.ops[at].block != cfg.entry { return true; }
    let mut bound = false;
    for op in &cfg.ops[..=at] {
        if op.kind == SC_COPY && op.subkind < SC_COPY_ADDRESS && op.flags == 0
            && root_kind(root_key(cfg, op.dst)) == SC_ROOT_TEMP { continue; }
        if root_key(cfg, op.src) == key { return true; }
        // A plain assignment repeats its destination in place.
        if root_key(cfg, op.place) == key && !(op.kind == SC_ASSIGN && op.place == op.dst) { return true; }
        if matches!(op.kind, SC_CALL | SC_UNINIT) {
            let start = op.aux as usize;
            let Some(values) = cfg.values.get(start..) else { return true };
            let Some(args) = values.get(..op.target as usize) else { return true };
            if args.iter().any(|&arg| root_key(cfg, arg) == key) { return true; }
        }
        if root_key(cfg, op.dst) == key {
            if bound || cfg.places[op.dst as usize].projection_len != 0 { return true; }
            if op.kind != SC_COPY && !(op.kind == SC_ASSIGN && op.subkind == op_code(crate::ast::AssignOp::Set)) {
                return true;
            }
            bound = true;
        }
    }
    !bound
}

// Follow each selected component back to its own initializer. A literal for
// the enclosing record does not establish the origin of an opaque component.
fn literal_source(c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, mut key: u64) -> Option<u64> {
    use crate::check::scfg::summary::{call_summary, call_store_edges, direct_call_id};
    let end = st.current_op.checked_sub(1)? as usize;
    let block = cfg.ops.get(end)?.block;
    let mut isolated = None;
    for (at, o) in cfg.ops[..end].iter().enumerate().rev() {
        if key & (1 << 52) != 0 || !local_temp(key) || o.block != block || o.kind == SC_SWAP { return None; }
        let root = root_only(key);
        if o.kind == SC_CALL {
            if root_key(cfg, o.dst) == root || o.origin_expr == SC_NO { return None; }
            direct_call_id(c, o.origin_expr)?;
            let fx = call_summary(c, sum, o.origin_expr);
            if fx.invoke_p != 0 { return None; }
            let writes = fx.mut_p | fx.scalar_mut | fx.reset_p | fx.close_p != 0
                || !call_store_edges(c, sum, o.origin_expr).is_empty();
            if writes && isolated != Some(root) {
                if exposed(cfg, at, root) { return None; }
                isolated = Some(root);
            }
        }
        if !matches!(o.kind, SC_ASSIGN | SC_COPY | SC_MOVE | SC_BORROW) || o.dst == SC_NO { continue; }
        let dst = place_key(cfg, o.dst);
        let p = cfg.places.get(o.dst as usize)?;
        if p.projection_len != 0 {
            if root_kind(dst) == SC_ROOT_TEMP && o.kind == SC_COPY && o.place == SC_NO {
                if let Some(source) = copy_dep_place(key, place_key(cfg, o.src), dst) { key = source; }
                continue;
            }
            if o.kind != SC_ASSIGN || p.projection_len != 1 || dst & (1 << 52) != 0 { return None; }
            let part = cfg.projections.get(p.projection_start as usize)?;
            if part.kind != SC_PROJ_FIELD || !is_slice_or_str_expr(c, part.origin_expr) { return None; }
            continue;
        }
        if dst != root { continue; }
        if !matches!(o.kind, SC_ASSIGN | SC_COPY) { return None; }
        if root_kind(dst) == SC_ROOT_TEMP && o.kind == SC_ASSIGN && o.src == SC_NO
            && matches!(c.program.arena.exprs.get(o.origin_expr as usize), Some((Expr::StructLit { .. }, _))) {
            if key == dst { return Some(key); }
            continue;
        }
        key = copy_dep_place(key, record_source(c, cfg, st, *o)?, dst)?;
    }
    None
}

fn field_summary(literal: u64, deps: &[Dep], d: Dep) -> bool {
    let same = |p: &Dep| {
        !p.conditional && p.generation == d.generation && p.target == d.target
            && p.origin == d.origin && p.storage == d.storage && p.kind == d.kind
            && p.address == d.address && p.epoch == d.epoch
    };
    let projected = |key| deps.iter().any(|p| {
        p.place != key && root_only(p.place) == root_only(key) && p.place & (1 << 52) == 0
            && same(p)
            && copy_dep_place(p.place, 0, key).is_some()
    });
    deps.iter().any(|p| p.place == literal && same(p)) && projected(literal)
}

// A handle is read as one value. Follow live addresses, preserving original
// generations and the condition under which each backing is reachable.
pub(super) fn retain(c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, dst: u64, src: u64, bits: u64) -> u64 {
    // For (*pp).field keep both pointer bindings whole. Only the selected
    // record past two exact loads can use the field mask.
    let via = bits & (1 << 63) != 0;
    let indirect_field = via && bits & (1 << 62) != 0;
    let fields = if via { bits & ((1 << 62) - 1) } else { bits };
    let binding = if via { 0 } else { fields };
    let count = st.deps.len();
    if count == 0 { return binding; }
    let pointer = if via {
        assign::local_address(&st.deps, src).filter(|&p| {
            if p != root_only(p) { return false; }
            let Some(record) = assign::local_address(&st.deps, p) else { return false };
            // The selected pointer must lead outside the record, never into a sibling.
            !indirect_field || assign::local_address(&st.deps, compose_field(record, fields.trailing_zeros().into()))
                .is_some()
        })
    } else { Some(src) };
    let mut pending = vec![(src, binding, false)];
    let mut head = 0;
    while head < pending.len() {
        let (key, mask, inherited) = pending[head];
        let mut checked = u64::MAX;
        let mut literal = None;
        head += 1;
        for i in 0..count {
            let d = st.deps[i];
            if d.place == dst || d.target == dst || capture::marker(&d) || !overlap(d.place, key) { continue; }
            // Only an ancestor of the selection can duplicate a loan outside it.
            if !st.saturated && local_temp(key) && !d.conditional && d.physical()
                && (key | d.place) & (1 << 52) == 0
                && (d.place != key || mask != 0) && copy_dep_place(key, 0, d.place).is_some() {
                if checked != d.place {
                    checked = d.place;
                    literal = literal_source(c, cfg, st, sum, checked);
                }
                if literal.is_some_and(|src| field_summary(src, &st.deps[..count], d)) { continue; }
            }
            if mask != 0 && d.place != key && let Some(suffix) = copy_dep_place(d.place, 0, key) {
                let bit = first_field_bit(suffix);
                if bit != 0 && mask & bit == 0 { continue; }
            }
            let conditional = inherited || d.conditional;
            if d.address && d.physical() && d.generation == 0 {
                let select = pointer == Some(key) && d.place == key && !conditional && d.target & (1 << 52) == 0;
                let next = (d.target, if select { fields } else { 0 }, conditional);
                if !pending.contains(&next) { pending.push(next); }
            }
            let _ = add_dep(st, Dep { place: dst, address: false, conditional, ..d });
        }
    }
    binding
}
