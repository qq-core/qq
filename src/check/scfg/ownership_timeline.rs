//! Enrich existing diagnostics while the default checker still uses legacy safety.
use super::Checked;
use crate::check::fx::FxMap;
use crate::span::{Diag, DiagBag, FileId, Level, SourceMap, Span};

fn same(a: Span, b: Span) -> bool { a.file == b.file && a.start == b.start }

type Index = FxMap<(&'static str, FileId, u32), Option<usize>>;
type TakeSites<'a> = FxMap<(FileId, u32, u32), Option<&'a Diag>>;

// Generic instances can share a span. Use only sites on which they agree.
fn index(by_site: &mut Index, rows: &[Diag], i: usize, at: Span) {
    let row = &rows[i];
    let entry = by_site.entry((row.code, at.file, at.start)).or_insert(Some(i));
    let Some(j) = *entry else { return };
    if i == j { return; }
    let Some(a) = &rows[j].timeline else { return };
    let Some(b) = &row.timeline else { return };
    if (a.owner, a.borrow, a.moved, a.end, a.cleanup, a.conflict)
        != (b.owner, b.borrow, b.moved, b.end, b.cleanup, b.conflict)
    {
        *entry = None;
    }
}

fn take_site(row: &Diag) -> Option<(FileId, u32, u32)> {
    if row.code != "E123" || row.hint.is_none() { return None; }
    let trace = row.timeline.as_ref()?;
    let (edit, moved, cleanup, mutation) = (trace.edit?, trace.moved?, trace.cleanup?, row.mutation?);
    (edit.file == row.span.file && edit.file == cleanup.file && same(edit, moved) && same(edit, mutation))
        .then_some((edit.file, edit.start, cleanup.start))
}

fn attach_take(d: &mut Diag, sites: &TakeSites<'_>) -> Option<()> {
    if d.code != "E123" || d.hint.is_some() || d.fix.is_some() { return None; }
    let origin = d.origin.as_ref()?;
    if origin.reason != "cleanup scheduled here" || origin.span.file != d.span.file { return None; }
    let src = (*sites.get(&(d.span.file, d.span.start, origin.span.start))?)?;
    let t = src.timeline.as_ref()?;
    if t.edit != Some(d.span) { return None; }
    d.timeline.as_mut()?.edit = t.edit;
    d.hint.clone_from(&src.hint);
    Some(())
}

fn attach(diags: &mut [Diag], rows: &[Diag]) {
    let mut sites = Index::default();
    let mut closes = Index::default();
    let mut take_sites = TakeSites::default();
    for (i, row) in rows.iter().enumerate() {
        if matches!(row.code, "E123" | "E130") && row.timeline.is_some() { index(&mut sites, rows, i, row.span); }
        // Parameter cleanups can share an exit. The field close identifies the owner
        // even when a return moves the graph's cleanup away from the declaration.
        if row.code == "E123" && let Some(at) = row.timeline.as_ref().and_then(|t| t.conflict)
            && row.mutation.is_some_and(|m| same(at, m)) && row.binding.is_some_and(|b| same(b, row.span))
        {
            index(&mut closes, rows, i, at);
        }
        if let Some(key) = take_site(row) {
            take_sites.entry(key).and_modify(|candidate| *candidate = None).or_insert(Some(row));
        }
    }
    for d in diags.iter_mut() {
        let close = d.origin.as_ref().and_then(|o| closes.get(&(d.code, o.span.file, o.span.start)));
        let Some(Some(i)) = close.or_else(|| sites.get(&(d.code, d.span.file, d.span.start))) else { continue };
        let src = &rows[*i];
        let Some(mut t) = src.timeline.clone() else { continue };
        // A move can be reported at its statement or at the moved operand.
        if d.code == "E130" {
            let (Some(a), Some(b)) = (d.mutation, src.mutation) else { continue };
            let Some(moved) = t.moved else {
                // Both checkers must identify the same invalidation and borrow.
                if same(a, b) && d.binding.zip(src.binding).is_some_and(|(a, b)| same(a, b))
                    && let Some(trace) = &mut d.timeline
                {
                    if t.borrow.is_some() && d.origin.is_none() { trace.owner = trace.owner.or(t.owner); }
                    trace.cleanup = trace.cleanup.or(t.cleanup);
                }
                continue;
            };
            if !same(a, b) && !same(a, moved) { continue; }
        }
        t.edit = None;
        d.timeline = Some(t);
    }
    // Ordinary safety rejects the move. The graph reports the later cleanup use.
    if !take_sites.is_empty() {
        for d in diags { let _ = attach_take(d, &take_sites); }
    }
}

pub(in crate::check) fn prefix(diags: &DiagBag) -> usize {
    let mut found = false;
    for d in &diags.items {
        if d.level != Level::Error { continue; }
        if d.timeline.is_none() { return 0; }
        found |= matches!(d.code, "E123" | "E130");
    }
    if found { diags.items.len() } else { 0 }
}

pub(in crate::check) fn enrich(c: &Checked, sm: &SourceMap, diags: &mut [Diag]) {
    // The solved graph supplies locations only. No extra diagnostic escapes.
    let mut evidence = DiagBag::default();
    let report = super::cutover::run(c, sm, &mut evidence);
    if report.summaries_converged && !report.findings_truncated && report.fns_failed == 0 && report.globals_failed == 0
        && report.fns_unconverged == 0 && report.globals_unconverged == 0
    {
        attach(diags, &evidence.items);
    }
}
