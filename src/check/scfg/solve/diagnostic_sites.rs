//! Diagnostic grouping for source reads and their lowered operands.
use super::*;

pub(super) const DIAG_TEMP_VIEW: u8 = 62;

// Match the direct local binding to the evaluated temporary and its statement cleanup.
pub(super) fn temporary_view(cfg: &Scfg, drop_no: u32, (key, origin): (u64, ScfgSpan),
                            closed: ScfgSpan, binding: Option<u64>, out: &mut Vec<Diag>) -> bool {
    if root_kind(key) != SC_ROOT_TEMP || root_only(key) != key { return false; }
    let Some((drop, before)) = cfg.ops.get(..drop_no as usize).and_then(|ops| ops.split_last()) else { return false };
    if drop.kind != SC_DROP || drop.subkind != 2 || drop.src != SC_NO || drop.aux == SC_NO
        || !cfg.places.get(drop.place as usize).is_some_and(|p| p.projection_len == 0)
        || drop.span != origin || drop.span != closed || place_key(cfg, drop.place) != key { return false; }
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
        if !out.contains(&d) { out.push(d); }
        return;
    }
    // Separate cells and ownership errors can share a source line.
    let take = exact || matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE | DIAG_PLACE_MOVE | DIAG_FIELD_MOVE | DIAG_GLOBAL_MOVE | DIAG_CONST_PAYLOAD | DIAG_ENUM_PAYLOAD
        | DIAG_CAPTURE_CLOSE | DIAG_OWNED_CLOSE | DIAG_CAPTURE_ELEMENT | DIAG_CAPTURE_MOVE | DIAG_CELL_VIEW
        | call::close_effects::DIAG_MANAGED_CLOSE | DIAG_MANAGED_MOVE);
    if out.iter().any(|x| x.kind == d.kind && x.primary.file == d.primary.file
        && x.primary.line == d.primary.line && (!take || x.primary.col == d.primary.col)) { return; }
    out.push(d);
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
