//! Diagnostic grouping for source reads and their lowered operands.
use super::*;

pub(super) const DIAG_TEMP_VIEW: u8 = 62;

// A branch result or composite element needs a stable owner even if the enclosing call reads it immediately.
pub(super) fn implicit_view(c: &Checked, cfg: &Scfg, facts: &Facts, op: ScfgOp, out: &mut Vec<Diag>) {
    let id = ExprId(op.origin_expr);
    let parent = ExprId(op.target);
    let Some((expr, _)) = c.program.arena.exprs.get(id.0 as usize) else { return };
    let ty = c.ty_of(id);
    if !matches!(expr, Expr::FStr(_))
        && (ty == crate::check::fx::NO_TY || !facts.owns(ty) || c.vec_buf_elem(ty).is_none()) {
        return;
    }
    if cfg.function(c).is_some_and(|f| {
        let effects = if f.is_test { f.inferred_effects } else { f.declared_effects };
        effects.0 & crate::types::Effects::MEM.0 != 0
    }) { return; }
    if !matches!(expr, Expr::FStr(_)) && temp_receiver::temporary_root(c, facts, id, false).is_none() { return; }
    // Only a direct argument can borrow its elements until the call returns.
    if matches!(expr, Expr::Call { .. } | Expr::Try(_))
        && c.drops.call_views.get(&parent).is_some_and(|v| v.slot != 0) {
        return;
    }
    let site = if matches!(c.program.arena.get_expr(parent).0, Expr::Coalesce { .. }) {
        cfg.ops.iter().rev().find(|o| o.kind == SC_EXIT && o.subkind == SC_BRANCH && o.origin_expr == parent.0)
            .map_or(op.span, |o| o.span)
    } else { op.span };
    emit(out, diag(DIAG_TEMP_VIEW, cfg, root_key(cfg, op.place), site, ScfgSpan::default(), ScfgSpan::default()));
}

impl Diag {
    // A fallback reports the whole expression. The loan still points to its operand.
    pub(in crate::check::scfg) fn implicit_owner(&self, cfg: &Scfg, origin: ScfgSpan) -> Option<(ExprId, ExprId)> {
        if self.kind != DIAG_TEMP_VIEW || self.invalidation.line != 0 { return None; }
        cfg.ops.iter().find(|op| op.kind == SC_BORROW && op.target2 == SC_VIEW_REQUIRES_OWNER
            && op.span == origin && root_key(cfg, op.place) == self.place)
            .map(|op| (ExprId(op.target), ExprId(op.origin_expr)))
    }
}

// Attach the binding before ordinary escape diagnostics group statements on a line.
pub(super) fn saved_implicit(c: &Checked, cfg: &Scfg, facts: &Facts, drop_no: u32, key: u64,
    closed: ScfgSpan, out: &mut Vec<Diag>) -> bool {
    let Some((drop, before)) = temporary_drop(cfg, drop_no, key, closed) else { return false; };
    if bind_view(out, key, closed) { return true; }
    // A nested arm can have a higher block index than its join. Replay only this owner's borrow.
    let Some(&op) = before.iter().rev().find(|o| o.kind == SC_BORROW && root_key(cfg, o.place) == key
        && (o.target2 == SC_VIEW_ON_SAVE || o.target2 == SC_VIEW_REQUIRES_OWNER && o.block > drop.block))
    else { return false; };
    implicit_view(c, cfg, facts, op, out);
    bind_view(out, key, closed)
}

fn bind_view(out: &mut Vec<Diag>, key: u64, closed: ScfgSpan) -> bool {
    let Some(view) = out.iter_mut().find(|r| r.kind == DIAG_TEMP_VIEW && r.place == key
        && r.invalidation.line == 0 && (r.origin.line == 0 || r.origin == closed)) else { return false };
    view.origin = closed;
    remove_expired_reads(out, key, closed, true);
    true
}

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
pub(super) fn check_forwarded_view(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, slot: u32, out: &mut Vec<Diag>) {
    for d in st.source_deps(place_key(cfg, slot)) {
        if !d.lifetime() || root_kind(d.target) != SC_ROOT_TEMP { continue; }
        if let Some(drop) = cfg.ops.iter().find(|o| o.kind == SC_DROP && o.subkind == 2
            && root_key(cfg, o.place) == root_only(d.target)) {
            // A constructor packs the loan. Its consumer can finish before statement cleanup.
            if matches!(super::super::summary::resolved_call(c, op.origin_expr),
                Some(ExprRes::EnumConstruct(..) | ExprRes::EnumVal(..))) { return; }
            // The format report already explains this backing owner.
            if out.iter().any(|row| matches!(row.kind, DIAG_FORMAT | DIAG_FORMAT_RESULT)
                && row.primary == d.origin) { continue; }
            emit(out, diag(DIAG_TEMP_VIEW, cfg, d.target, op.span, d.origin, drop.span));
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
        remove_expired_reads(out, loan.target, closed, false);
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
    remove_expired_reads(out, loan.target, closed, false);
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
    out.iter().any(|d| call_expiry(d, owner, closed)
        || d.kind == DIAG_TEMP_VIEW && d.place == root_only(owner) && d.invalidation.line == 0
            && closed.line != 0 && d.origin == closed)
}

// Group by source only after each cleanup has attached its binding.
// A deferred body can run on multiple exits with separate temporary keys.
pub(super) fn redundant_view(cfg: &Scfg, rows: &[Diag], kept: usize, d: &Diag) -> bool {
    if d.kind != DIAG_TEMP_VIEW { return false; }
    if d.invalidation.line == 0 {
        return rows[..kept].iter().any(|r| r.kind == d.kind && r.invalidation.line == 0
            && r.primary == d.primary && r.origin == d.origin);
    }
    // A call forwarding the same view adds no new information about the producer.
    rows.iter().any(|r| r.kind == d.kind && r.invalidation.line == 0 && r.place == root_only(d.place)
        && (r.primary == d.origin || r.origin == d.invalidation || r.implicit_owner(cfg, d.origin).is_some()))
}

fn expiry_read(d: &Diag) -> bool { d.kind == DIAG_ESCAPE && d.place != d.owner }

// Non-final operands stage their diagnostics before adding them to the shared list.
pub(super) fn redundant_expiry_read(out: &[Diag], d: &Diag) -> bool {
    expiry_read(d) && retained_reported(out, d.owner, d.invalidation)
}

// A join can be replayed before the branch that drops the temporary.
fn remove_expired_reads(out: &mut Vec<Diag>, owner: u64, closed: ScfgSpan, projected: bool) {
    out.retain(|d| !(expiry_read(d) && d.invalidation == closed
        && (d.owner == owner || projected && root_only(d.owner) == owner)));
}

pub(super) fn emit(out: &mut Vec<Diag>, d: Diag) { emit_grouped(out, d, false); }
fn emit_grouped(out: &mut Vec<Diag>, d: Diag, exact: bool) {
    if d.kind == DIAG_TEMP_VIEW {
        let mut at = out.len();
        for (i, row) in out.iter().enumerate() {
            if row.kind != d.kind || row.invalidation != d.invalidation { continue; }
            if row.place == d.place && row.primary == d.primary
                && (row.origin == d.origin || d.invalidation.line == 0 && d.origin.line == 0) { return; }
            // Joins and statement cleanup can visit the operands out of source order.
            if at == out.len() && (d.primary.start, d.origin.start) < (row.primary.start, row.origin.start) {
                at = i;
            }
            if d.invalidation.line != 0 && row.place == d.place && row.origin == d.origin {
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
    let exact = exact || d.kind == DIAG_NON_SEND && (d.primary.has_end || root_kind(d.place) == SC_ROOT_TEMP);
    let take = exact || matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE | DIAG_PLACE_MOVE | DIAG_FIELD_MOVE | DIAG_GLOBAL_MOVE | DIAG_CONST_PAYLOAD | DIAG_ENUM_PAYLOAD
        | DIAG_CAPTURE_CLOSE | DIAG_OWNED_CLOSE | DIAG_CAPTURE_ELEMENT | DIAG_CAPTURE_MOVE | DIAG_CELL_VIEW
        | call::close_effects::DIAG_MANAGED_CLOSE | DIAG_MANAGED_MOVE);
    // Lowering can read the same moved owner twice. Distinct owners need their own histories.
    let by_owner = d.kind == DIAG_MOVED || d.kind == DIAG_DBL_CLOSE && d.origin.line != 0 && d.origin == d.primary;
    if out.iter().any(|x| x.kind == d.kind && x.primary.file == d.primary.file && x.primary.line == d.primary.line
        && (x.primary.col == d.primary.col || !(take || d.kind == DIAG_ALIAS_MUT && distinct_calls(x, &d)))
        && (!by_owner || x.place == d.place)) { return; }
    out.push(d);
}
// A literal checks its own fields even inside a call that reports an operand.
fn distinct_calls(a: &Diag, b: &Diag) -> bool {
    let (call, arg) = if a.primary.start < b.primary.start { (a.primary, b) } else { (b.primary, a) };
    !call.has_end || call.end <= arg.primary.start || !arg.primary.has_end && arg.place == 0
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

fn emit_view_read(cfg: &Scfg, st: &State, key: u64, loan: Dep, mut d: Diag, out: &mut Vec<Diag>) {
    let current = cfg.ops.get(..st.current_op as usize).and_then(|ops| ops.split_last());
    // The generated cursor read uses the loop header as its source location.
    d.iteration_read = d.kind == DIAG_VIEW_MUT && current.is_some_and(|(read, _)|
        read.kind == SC_CALL && read.subkind == 4 && read.span == d.primary);
    // Direct reads of named values carry the same source and place. A projection may check the copied value again.
    let exact_loan = d.kind != DIAG_VIEW_MUT || (loan.place == key && root_kind(loan.target) == SC_ROOT_LOCAL && loan.physical());
    let exact = d.iteration_read || view_kind(d.kind) && exact_loan && root_kind(key) != SC_ROOT_TEMP
        && current.is_some_and(|(&read, earlier)|
            read.kind == SC_COPY && read.subkind == 0 && read.src != SC_NO && read.src == read.place
            && key == place_key(cfg, read.src) && read.span == d.primary && !failed_guard(cfg, earlier, key, &d, out));
    emit_grouped(out, d, exact);
}

pub(super) fn emit_exact(out: &mut Vec<Diag>, d: Diag) { emit_grouped(out, d, true); }

pub(super) fn read_event(xs: &[Event], key: u64) -> Option<ScfgSpan> {
    let root = root_only(key);
    event(xs, key).or_else(|| (root != key).then(|| event(xs, root)).flatten()).map(|i| xs[i].span)
}

pub(super) fn check_read_loans(
    cfg: &Scfg, st: &State, key: u64, span: ScfgSpan, out: &mut Vec<Diag>, field: Option<u64>,
) {
    let rk = root_only(key);
    let exact = key != rk && st.deps.iter().any(|d| d.place == key);
    for d in &st.deps {
        if d.place != key && (exact || d.place != rk) { continue; }
        if let Some(place) = field && !st.deps.contains(&Dep { place, ..*d }) { continue; }
        if key != rk && !exact && d.place == rk && d.kind == 0 { continue; }
        if return_drop(cfg, st, *d) { continue; }
        let tk = d.target;
        let invalidation = |xs: &[Event]| read_event(xs, tk);
        // The address records its first invalidation even if the owner closed later.
        if d.lifetime()
            && let Some((closed, inv)) = invalidation(&st.closed).map(|s| (true, s))
                .or_else(|| invalidation(&st.moved).map(|s| (false, s)))
            && !(closed && root_kind(tk) == SC_ROOT_LOCAL && d.address && d.reset_op != 0
                && invalidation_span(cfg, st, *d, inv) != inv)
        {
            if adjacent_anchor(cfg, st, key, *d) { continue; }
            let kind = if !closed { DIAG_VIEW_MOVED }
                else if root_kind(tk) == SC_ROOT_TEMP { DIAG_ESCAPE } else { DIAG_VIEW_CLOSED };
            if kind == DIAG_ESCAPE {
                if retained_reported(out, tk, inv) { continue; }
                if !d.conditional
                    && temporary_view(cfg, d.reset_op, (tk, d.origin), inv, None, out)
                {
                    return;
                }
            }
            let fault = Diag { owner: tk, ..diag(kind, cfg, d.place, span, d.origin, inv) };
            emit_view_read(cfg, st, key, *d, fault, out);
            return;
        }
        if d.generation != 0 {
            let d = reach::stale_origin(cfg, st, d);
            let mut fault = drop_mut::view(cfg, *d, span, invalidation_span(cfg, st, *d, span));
            if reach::operand_conflict(cfg, st, *d) { fault.kind = DIAG_ALIAS_MUT; }
            let mut ops = cfg.ops.get(..st.current_op as usize).unwrap_or_default().windows(2);
            if fault.kind == DIAG_VIEW_MUT && !out.is_empty()
                && let Some([init, edge]) = ops.by_ref().rev().take_while(|p| p[1].span == span)
                    .find(|p| p[0].span == span && p[0].kind == SC_CALL && p[0].subkind == 3)
                && ops.skip(init.aux as usize).any(|p| out.iter().any(|r| {
                    r.kind == fault.kind && r.primary == p[0].span
                        && (r.invalidation == fault.invalidation && r.origin == fault.origin
                            || cfg.ops.get(d.reset_op.wrapping_sub(1) as usize).is_some_and(|reset| {
                                !solve_run::postorder_from(cfg, reset.block, init.block)
                                    .contains(&(edge.target as usize))
                            }))
                }))
            {
                continue;
            }
            emit_view_read(cfg, st, key, *d, fault, out);
            return;
        }
    }
}
