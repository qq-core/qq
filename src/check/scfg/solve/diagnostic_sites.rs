//! Diagnostic grouping for source reads and their lowered operands.
use super::*;

pub(super) const DIAG_TEMP_VIEW: u8 = 62;

fn temporary_drop(cfg: &Scfg, drop_no: u32, key: u64, closed: ScfgSpan) -> Option<(&ScfgOp, &[ScfgOp])> {
    if root_kind(key) != SC_ROOT_TEMP || root_only(key) != key { return None; }
    let (drop, before) = cfg.ops.get(..drop_no as usize)?.split_last()?;
    (drop.kind == SC_DROP && drop.subkind == 2 && drop.src == SC_NO && drop.aux != SC_NO
        && cfg.places.get(drop.place as usize).is_some_and(|p| p.projection_len == 0)
        && drop.span == closed && place_key(cfg, drop.place) == key).then_some((drop, before))
}

// Match the direct local binding to the evaluated temporary and its statement cleanup.
pub(super) fn temporary_view(cfg: &Scfg, drop_no: u32, (key, origin): (u64, ScfgSpan),
                            closed: ScfgSpan, binding: Option<u64>, out: &mut Vec<Diag>) -> bool {
    let Some((drop, before)) = temporary_drop(cfg, drop_no, key, closed) else { return false; };
    if drop.span != origin { return false; }
    let mut prior = before.iter().rev().take_while(|op| op.block == drop.block);
    if !prior.any(|op| {
        op.kind == SC_BORROW && op.subkind == 0 && op.flags == 1 && op.span == origin
            && op.src == drop.place && op.place == drop.place && op.origin_expr == drop.aux
            && cfg.places.get(op.dst as usize).is_some_and(|p| p.root_kind == SC_ROOT_LOCAL && p.projection_len == 0)
            && binding.is_none_or(|key| key == place_key(cfg, op.dst))
    }) { return false; }
    let Some(producer) = prior.find(|op| op.kind == SC_CALL && op.dst == drop.place && op.origin_expr == drop.aux)
        else { return false };
    emit(out, diag(DIAG_TEMP_VIEW, cfg, key, producer.span, origin, ScfgSpan::default()));
    true
}

// A returned view must keep each backing owner alive.
pub(super) fn check_forwarded_view(cfg: &Scfg, st: &State, slot: u32, span: ScfgSpan, out: &mut Vec<Diag>) {
    for d in st.source_deps(place_key(cfg, slot)) {
        if !d.lifetime() || root_kind(d.target) != SC_ROOT_TEMP { continue; }
        if let Some(drop) = cfg.ops.iter().find(|o| o.kind == SC_DROP && o.subkind == 2
            && root_key(cfg, o.place) == root_only(d.target)) {
            // The format report already explains this backing owner.
            if out.iter().any(|row| matches!(row.kind, DIAG_FORMAT | DIAG_FORMAT_RESULT)
                && row.primary == d.origin) { continue; }
            emit(out, diag(DIAG_TEMP_VIEW, cfg, d.target, span, d.origin, drop.span));
            break;
        }
    }
}

// Attribute the expired view only when one evaluated call argument carries this exact loan.
pub(super) fn retained_temporary(cfg: &Scfg, st: &State, drop_no: u32, loan: Dep,
                                 closed: ScfgSpan, out: &mut Vec<Diag>) -> bool {
    if root_kind(loan.place) != SC_ROOT_LOCAL { return false; }
    let Some((drop, before)) = temporary_drop(cfg, drop_no, loan.target, closed) else { return false; };
    if out.iter().any(|d| call_expiry(d, loan.target, closed) && d.origin == loan.origin) {
        remove_expired_reads(out, loan.target, closed);
        return true;
    }
    let Some(producer) = before.iter().rposition(|op| op.dst == drop.place && op.origin_expr == drop.aux)
        else { return false; };
    let ops = &before[producer + 1..];
    let mut call = None;
    for op in ops {
        if argument_places(cfg, op).iter().any(|&slot| {
            let key = place_key(cfg, slot);
            key != loan.place && st.deps.iter().any(|d| d.place == key && d.target == loan.target
                && d.origin == loan.origin && d.lifetime())
        }) && call.replace(op.span).is_some() { return false; }
    }
    let Some(call) = call.or_else(|| lowered_argument(cfg, ops, drop.place, before[producer].span, loan.origin))
        else { return false; };
    remove_expired_reads(out, loan.target, closed);
    emit(out, diag(DIAG_TEMP_VIEW, cfg, loan.target, call, loan.origin, closed));
    true
}

fn argument_places<'a>(cfg: &'a Scfg, op: &ScfgOp) -> &'a [u32] {
    if op.kind != SC_CALL { return &[]; }
    let start = op.aux as usize;
    cfg.values.get(start..start.saturating_add(op.target as usize)).unwrap_or_default()
}

// A later operand can branch and release earlier argument slots. Follow the
// evaluated operand from this owner. A point and a range can name the same source.
fn lowered_argument(cfg: &Scfg, ops: &[ScfgOp], owner: u32, born: ScfgSpan, origin: ScfgSpan) -> Option<ScfgSpan> {
    let mut values = vec![owner];
    let mut call = None;
    for op in ops {
        if argument_places(cfg, op).iter().any(|slot| values.contains(slot) && (*slot != owner || same_site(born, origin)))
            && call.replace(op.span).is_some() { return None; }
        if same_site(op.span, origin) && matches!(op.kind, SC_COPY | SC_BORROW | SC_CALL)
            && cfg.places.get(op.dst as usize).is_some_and(|p| p.root_kind == SC_ROOT_TEMP && p.projection_len == 0)
            && (values.contains(&op.src) || values.contains(&op.place)) && !values.contains(&op.dst) {
            values.push(op.dst);
        }
    }
    call
}

fn call_expiry(d: &Diag, owner: u64, closed: ScfgSpan) -> bool {
    d.kind == DIAG_TEMP_VIEW && d.place == owner && closed != ScfgSpan::default() && d.invalidation == closed
}

// A read can rebind the source span of a copied loan. The temporary key still identifies its owner.
pub(super) fn retained_reported(out: &[Diag], owner: u64, closed: ScfgSpan) -> bool {
    out.iter().any(|d| call_expiry(d, owner, closed))
}

fn expiry_read(d: &Diag) -> bool { d.kind == DIAG_ESCAPE && d.place != d.owner }

// Non-final operands stage their diagnostics before adding them to the shared list.
pub(super) fn redundant_expiry_read(out: &[Diag], d: &Diag) -> bool {
    expiry_read(d) && retained_reported(out, d.owner, d.invalidation)
}

// A join can be replayed before the branch that drops the temporary.
fn remove_expired_reads(out: &mut Vec<Diag>, owner: u64, closed: ScfgSpan) {
    out.retain(|d| !(expiry_read(d) && d.owner == owner && d.invalidation == closed));
}

fn same_send_call(d: &Diag, call: ScfgSpan) -> bool {
    let operand = d.primary;
    if d.kind != DIAG_NON_SEND || operand.file != call.file || operand.line != call.line { return false; }
    if operand.col == call.col { return true; }
    // The operand check can carry only a point, as it does for a record literal.
    d.place != 0 && call.start < operand.start && operand.start < call.end
}

pub(super) fn emit(out: &mut Vec<Diag>, d: Diag) { emit_grouped(out, d, false); }
fn emit_grouped(out: &mut Vec<Diag>, d: Diag, exact: bool) {
    if d.kind == DIAG_NON_SEND && d.place == 0 && d.primary.has_end {
        if !out.iter().any(|x| same_send_call(x, d.primary)) { out.push(d); }
        return;
    }
    if d.kind == DIAG_TEMP_VIEW {
        let mut at = out.len();
        for (i, row) in out.iter().enumerate() {
            if *row == d { return; }
            if d.invalidation.line == 0 || row.kind != d.kind || row.invalidation != d.invalidation { continue; }
            // Call evaluation and statement cleanup visit operands in opposite orders.
            if at == out.len() && (d.primary.start, d.origin.start) < (row.primary.start, row.origin.start) {
                at = i;
            }
            if row.place == d.place && row.origin == d.origin {
                if nested_view(row.primary, d.primary, d.origin) { return; }
                if nested_view(d.primary, row.primary, d.origin) {
                    out.remove(i);
                    break;
                }
            }
        }
        out.insert(at, d);
        return;
    }
    // Separate cells and ownership errors can share a source line.
    let take = exact || matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE | DIAG_PLACE_MOVE | DIAG_FIELD_MOVE | DIAG_GLOBAL_MOVE | DIAG_CONST_PAYLOAD | DIAG_ENUM_PAYLOAD
        | DIAG_CAPTURE_CLOSE | DIAG_OWNED_CLOSE | DIAG_CAPTURE_ELEMENT | DIAG_CAPTURE_MOVE | DIAG_CELL_VIEW
        | call::close_effects::DIAG_MANAGED_CLOSE | DIAG_MANAGED_MOVE);
    // Different owners can share an implicit cleanup site at function exit.
    let cleanup = d.kind == DIAG_DBL_CLOSE && d.origin.line != 0 && d.origin == d.primary;
    if out.iter().any(|x| x.kind == d.kind && x.primary.file == d.primary.file
        && x.primary.line == d.primary.line && (!take || x.primary.col == d.primary.col)
        && (!cleanup || x.place == d.place)) { return; }
    out.push(d);
}
// Keep the outer call only when the same loan originates inside both calls.
fn nested_view(outer: ScfgSpan, inner: ScfgSpan, origin: ScfgSpan) -> bool {
    outer.file == inner.file && inner.file == origin.file && outer.start < inner.start
        && inner.start <= origin.start && origin.start < inner.end && inner.end <= outer.end
}

fn view_kind(kind: u8) -> bool { matches!(kind, DIAG_VIEW_CLOSED | DIAG_VIEW_MOVED | DIAG_VIEW_MUT) }

fn same_site(a: ScfgSpan, b: ScfgSpan) -> bool {
    (a.file, a.line, a.col) == (b.file, b.line, b.col)
}

// The guard already checked the loan before introducing the payload binding.
fn failed_guard(cfg: &Scfg, earlier: &[ScfgOp], key: u64, d: &Diag, out: &[Diag]) -> bool {
    if root_kind(key) != SC_ROOT_LOCAL || !out.iter().any(|r| r.kind == d.kind && r.invalidation == d.invalidation
        && r.origin == d.origin && r.primary.file == d.primary.file && r.primary.line == d.primary.line) { return false; }
    let Some(at) = earlier.iter().rposition(|o| place_key(cfg, o.dst) == key) else { return false };
    let Some([branch, bind]) = at.checked_sub(1).and_then(|i| earlier.get(i..=at)) else { return false };
    if bind.kind != SC_COPY || bind.place != SC_NO || branch.kind != SC_EXIT || branch.subkind != SC_BRANCH
        || branch.flags != SC_GUARD || branch.target != bind.block || branch.src != bind.src
        || branch.span != bind.span { return false; }
    out.iter().any(|r| r.kind == d.kind && r.invalidation == d.invalidation && r.origin == d.origin && same_site(r.primary, bind.span))
}

pub(super) fn emit_view_read(cfg: &Scfg, st: &State, key: u64, loan: Dep, mut d: Diag, out: &mut Vec<Diag>) {
    let current = cfg.ops.get(..st.current_op as usize).and_then(|ops| ops.split_last());
    // The generated cursor read uses the loop header as its source location.
    d.iteration_read = d.kind == DIAG_VIEW_MUT && current.is_some_and(|(read, _)|
        read.kind == SC_CALL && read.subkind == 4 && read.span == d.primary);
    // Direct reads of named values carry the same source and place. A projection may check the copied value again.
    let exact_loan = d.kind != DIAG_VIEW_MUT || (loan.place == key && root_kind(loan.target) == SC_ROOT_LOCAL && loan.physical());
    let exact = view_kind(d.kind) && exact_loan && root_kind(key) != SC_ROOT_TEMP
        && current.is_some_and(|(&read, earlier)|
            read.kind == SC_COPY && read.subkind == 0 && read.src != SC_NO && read.src == read.place
            && key == place_key(cfg, read.src) && read.span == d.primary && !failed_guard(cfg, earlier, key, &d, out));
    emit_grouped(out, d, exact);
}

pub(super) fn emit_exact(out: &mut Vec<Diag>, d: Diag) { emit_grouped(out, d, true); }
