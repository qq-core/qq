//! One ordered set of source events supplies both display and machine diagnostics.
use super::{Diag, SourceMap, Span, json_esc, terminal_esc};
use std::fmt::Write;

#[derive(Clone, Debug, Default)]
pub(crate) struct Timeline {
    pub owner: Option<Span>,
    pub borrow: Option<Span>,
    pub moved: Option<Span>,
    pub end: Option<Span>,
    pub cleanup: Option<Span>,
    pub conflict: Option<Span>,
    pub edit: Option<Span>,
}

// CFG sites can be zero-width even when the source operand covers an identifier.
fn same_site(a: Span, b: Span) -> bool {
    a.file == b.file && a.start == b.start
}

pub(super) fn related_note(d: &Diag, site: Span, mutation: bool) -> Option<&'static str> {
    let at = |s: Option<Span>| s.is_some_and(|s| same_site(s, site));
    if d.code == "E132" {
        if same_site(site, d.span) || !mutation && at(d.mutation) { return None; }
        return Some(if mutation { "conflicting call here" }
            else if d.timeline.as_ref().is_some_and(|t| t.moved.is_some()) { "closure address needed here" }
            else { "conflicting operand here" });
    }
    if let Some(t) = &d.timeline {
        // A move at the conflicting expression can describe an attempted transfer.
        if mutation && at(t.moved) && !same_site(site, t.conflict.unwrap_or(d.span)) { return Some("owner moved here"); }
        if !mutation && d.code == "E123" {
            if at(t.owner) { return Some("owner created here"); }
            if at(t.cleanup) { return Some("cleanup scheduled here"); }
            if at(t.borrow) { return Some("view declared here"); }
        }
    }
    // A note that adds neither a location nor a role can repeat the primary error.
    if d.code == "E123" && (same_site(site, d.span) || !mutation && at(d.mutation)) { return None; }
    Some(match (d.code, mutation) {
        ("E123", true) => "related ownership operation here",
        ("E123", false) => "related ownership location",
        (_, true) => "borrow invalidated here",
        (_, false) => "view declared here",
    })
}

impl Timeline {
    fn events(&self, d: &Diag) -> impl Iterator<Item = (&'static str, &'static str, Span)> {
        // One move can also end the borrow. Prefer the transferring expression
        // over a second copy of its location, then keep cleanup execution order.
        let conflict = self.conflict.unwrap_or(d.span);
        let (mut borrow, mut end, mut moved, mut cleanup) = (self.borrow, self.end, self.moved, self.cleanup);
        let mut owner = self.owner;
        let distinct = |s: &Span| !same_site(*s, conflict);
        match d.code {
            "E130" => {
                borrow = borrow.or(d.binding.filter(distinct));
                end = end.or(d.mutation.filter(distinct));
                if let Some(o) = d.origin.as_ref().filter(|o| distinct(&o.span)) {
                    match o.reason.as_str() {
                        "owner declared here" => owner = owner.or(Some(o.span)),
                        "iteration starts here" => borrow = borrow.or(Some(o.span)),
                        _ => {}
                    }
                }
            }
            "E132" => {
                borrow = borrow.or(d.origin.as_ref().map(|o| o.span).filter(distinct));
            }
            "E123" if d.origin.as_ref().is_some_and(|o| o.reason == "cleanup scheduled here") => {
                cleanup = d.origin.as_ref().map(|o| o.span);
                moved = Some(conflict);
            }
            _ => {}
        }
        let causes = usize::from(borrow.is_some()) + usize::from(moved.or(end).is_some()) + usize::from(cleanup.is_some());
        let label = if moved.is_some_and(|s| same_site(s, conflict)) { "conflicting move" } else { "owner moved" };
        let borrow_label = match (d.code, moved.is_some()) {
            ("E132", true) => "closure address needed",
            ("E132", false) => "conflicting operand",
            _ => "borrow starts",
        };
        [
            ("owner_created", "owner created", owner.filter(|_| causes < 3)),
            ("borrow_origin", borrow_label, borrow),
            ("move_site", label, moved),
            ("borrow_end", "borrow ends", end.filter(|_| moved.is_none())),
            ("conflict_op", "conflict", Some(conflict)),
            ("deferred_cleanup", "deferred cleanup", cleanup),
        ].into_iter().filter_map(|(kind, label, at)| Some((kind, label, at?)))
    }

    pub(super) fn human(&self, sm: &SourceMap, d: &Diag, out: &mut String) {
        let mut started = false;
        let mut moved = None;
        for (kind, label, site) in self.events(d) {
            let Some(file) = sm.files.get(site.file.0 as usize) else { continue };
            if kind == "conflict_op" && (moved.is_some_and(|s| same_site(s, site))
                || (!started && same_site(site, d.span) && self.cleanup.is_none()))
            {
                continue;
            }
            if kind == "move_site" { moved = Some(site); }
            let (line, col) = file.line_col(site.start);
            out.push_str(if started { " -> " } else { "  timeline: " });
            started = true;
            let _ = write!(out, "{label} at ");
            if site.file != d.span.file { let _ = write!(out, "{}:", terminal_esc(&file.name)); }
            let _ = write!(out, "{line}:{col}");
        }
        if started { out.push('\n'); }
    }

    pub(super) fn json(&self, sm: &SourceMap, d: &Diag, out: &mut String) {
        out.push_str(",\"timeline\":[");
        let mut sep = "";
        for (kind, _, site) in self.events(d) {
            let Some(file) = sm.files.get(site.file.0 as usize) else { continue };
            let (line, col) = file.line_byte_col(site.start);
            let _ = write!(out, "{sep}{{\"kind\":\"{kind}\",\"file\":\"{}\",\"line\":{line},\"col\":{col}}}", json_esc(&file.name));
            sep = ",";
        }
        out.push(']');
    }
}
