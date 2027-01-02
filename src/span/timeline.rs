//! One ordered set of source events supplies both display and machine diagnostics.
use super::{Diag, SourceMap, Span, json_esc, terminal_esc};
use std::fmt::Write;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct Timeline {
    pub owner: Option<Span>,
    pub borrow: Option<Span>,
    // The binding to check when reconciling a reassigned view or a conditional close.
    pub binding: Option<Span>,
    pub moved: Option<Span>,
    pub end: Option<Span>,
    pub cleanup: Option<Span>,
    pub conflict: Option<Span>,
    pub edit: Option<Span>,
    pub conditional_close: bool,
    pub partial_close: bool,
    pub iteration: bool,
    pub later_iteration: bool,
    pub closed_read: bool,
    pub close_moved: bool,
}

impl super::DiagBag {
    // An inner defer has already marked the conflicts in its own body.
    pub(crate) fn mark_deferred_aliases(&mut self, first: usize, site: Span) {
        for d in &mut self.items[first..] {
            if d.code == "E132" && let Some(t) = &mut d.timeline { t.cleanup.get_or_insert(site); }
        }
    }

    // Only a new diagnostic after the back edge needs an iteration hint.
    pub(crate) fn mark_later_iteration(&mut self, first: usize) {
        for d in &mut self.items[first..] {
            if d.code == "E130" && let Some(t) = &mut d.timeline { t.later_iteration = true; }
        }
    }
}

// CFG sites can be zero-width even when the source operand covers an identifier.
fn same_site(a: Span, b: Span) -> bool {
    a.file == b.file && a.start == b.start
}

pub(super) fn related_note(d: &Diag, site: Span, mutation: bool) -> Option<&'static str> {
    let at = |s: Option<Span>| s.is_some_and(|s| same_site(s, site));
    let repeated = same_site(site, d.span) || !mutation && at(d.mutation);
    if d.code == "E132" {
        if repeated { return None; }
        return Some(if mutation { "conflicting call here" }
            else if d.timeline.as_ref().is_some_and(|t| t.moved.is_some()) { "closure address needed here" }
            else if d.origin.is_some() && d.mutation.is_none() { "local declared here" }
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
    if repeated { return None; }
    Some(match (d.code, mutation) {
        ("E123", true) => "related ownership operation here",
        ("E123", false) => "related ownership location",
        ("E122", false) => "borrow starts here",
        ("E130", false) if d.mutation.is_some_and(|s| same_site(s, d.span)) => "borrow starts here",
        (_, true) => "borrow invalidated here",
        (_, false) => "view declared here",
    })
}

impl Timeline {
    pub(crate) fn compact_help(&self, d: &Diag) -> Option<&'static str> {
        self.resolved(d).1
    }

    fn events(&self, d: &Diag) -> impl Iterator<Item = (&'static str, &'static str, Span)> {
        // One move can also end the borrow. Prefer the transferring expression
        // over a second copy of its location, then keep cleanup execution order.
        let conflict = self.conflict.unwrap_or(d.span);
        let (owner, borrow, moved, cleanup) = (self.owner, self.borrow, self.moved, self.cleanup);
        // The end of an owner supplies close advice. Only a view has a borrow end.
        let end = self.end.filter(|_| d.code == "E130");
        let causes = usize::from(borrow.is_some()) + usize::from(moved.or(end).is_some()) + usize::from(cleanup.is_some());
        let label = if moved.is_some_and(|s| same_site(s, conflict)) { "conflicting move" } else { "owner moved" };
        let borrow_label = match (d.code, moved.is_some()) {
            ("E132", true) => "closure address needed",
            ("E132", false) if d.origin.as_ref().is_some_and(|o| o.reason == "address needed here") => "address needed",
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

    fn resolved(&self, d: &Diag) -> (Self, Option<&'static str>) {
        if let Some(kind) = d.close_help {
            // A graph double close at a direct receiver can supply the current owner.
            let trace = if self.conflict.is_some() { self.clone() } else { Self { owner: self.owner, ..Self::default() } };
            let help = match kind {
                super::CloseHelp::Container => "leave cleanup to the container, or remove the whole element outside iteration and let it close at scope exit",
                super::CloseHelp::Result => "build the result from input that outlives this scope, or copy the data into a longer-lived owner",
                super::CloseHelp::Borrowed => "remove the close here and let the owner handle cleanup",
            };
            return (trace, Some(help));
        }
        let mut result = self.clone();
        let conflict = result.conflict.unwrap_or(d.span);
        let distinct = |s: &Span| !same_site(*s, conflict);
        match d.code {
            "E130" => {
                result.borrow = result.borrow.or(d.binding.filter(distinct));
                result.end = result.end.or(d.mutation.filter(distinct));
                if let Some(o) = d.origin.as_ref().filter(|o| distinct(&o.span)) {
                    match o.reason.as_str() {
                        "owner declared here" => result.owner = result.owner.or(Some(o.span)),
                        "iteration starts here" => result.borrow = result.borrow.or(Some(o.span)),
                        _ => {}
                    }
                }
            }
            "E132" => {
                result.borrow = result.borrow.or(d.origin.as_ref().map(|o| o.span).filter(distinct));
            }
            "E123" if d.origin.as_ref().is_some_and(|o| o.reason == "cleanup scheduled here") => {
                result.cleanup = d.origin.as_ref().map(|o| o.span);
                result.moved = Some(conflict);
            }
            _ => {}
        }
        let Self { borrow, end, moved, cleanup, .. } = result;
        // Keep advice tied to the same evidence as the rendered events.
        // A checked replacement already has a more specific suggestion.
        let help = match d.code {
            "E123" if self.edit.is_some() && d.hint.is_some() => None,
            "E123" if d.msg == super::FIELD_MOVE_MSG && moved.is_some_and(|s| same_site(s, conflict)) => {
                Some("use '.take()' on a live mutable field if it returns the whole field value")
            }
            "E123" if self.partial_close && d.origin.is_none() => Some("leave the fields live so the owner can close them together"),
            "E123" if self.conditional_close => Some("leave the value live on every path through the helper and let the caller close it after its last use"),
            "E123" if end.is_some() => Some("close this value once on each path, after its last use"),
            "E123" if cleanup.is_some() && moved.is_some() => {
                // The later cleanup can repeat an error already reported at the move.
                moved.filter(|&at| same_site(at, conflict)).map(|_| "borrow the value here, or transfer cleanup to the new owner")
            }
            "E123" if cleanup.is_some() => Some("let the scheduled cleanup run. Use a smaller scope to close sooner or a new binding for a replacement"),
            "E123" if moved.is_some_and(|s| same_site(s, conflict)) => Some("borrow with '&' where a reference is accepted, or supply a fresh owner for each move"),
            "E123" if self.close_moved && moved.is_some() => {
                Some("remove this close. The new owner handles cleanup even on error")
            }
            "E123" if moved.is_some() => Some("use the value before moving it, or borrow it instead"),
            "E123" if self.closed_read => {
                Some("finish using this value before cleanup on every path, or use a fresh binding for its replacement")
            }
            "E130" if moved.is_some() => Some("read the view before the move, or borrow again if you can access the new owner"),
            "E130" if borrow.is_some() && (self.iteration
                || d.origin.as_ref().is_some_and(|o| o.reason == "iteration starts here")) => {
                Some("finish iterating before changing the collection, or save the changes to apply after the loop")
            }
            "E130" if self.later_iteration && end.is_some() && cleanup.is_none() => {
                Some(if borrow.is_some() {
                    "the checker assumes a later iteration may read this view. Borrow at each use or store owned data"
                } else {
                    "a later iteration may read this view. Write in a separate loop first if safe, or store owned data"
                })
            }
            "E130" if end.is_some() => Some("save the data before the change or rebuild the view from a live owner. Copying the view keeps the same borrow"),
            "E130" if borrow.is_some() && d.mutation.is_none() => Some("keep the owner live until the last use of the view, or copy the data while the view is valid"),
            "E132" if borrow.is_some() && moved.is_some() => Some("pass an argument that leaves the closure in place until the call returns"),
            "E132" if borrow.is_some() && d.origin.as_ref().is_some_and(|o| o.reason == "address needed here") => {
                Some("if order permits, mutate first. Save the result, then index or assign through the owner")
            }
            "E132" if borrow.is_some() => Some("use separate storage for the two operands, or copy the data you need before the mutable borrow"),
            "E132" => Some("use separate storage, or finish the mutation before borrowing the value"),
            _ => None,
        };
        (result, help)
    }

    pub(super) fn human(&self, sm: &SourceMap, d: &Diag, out: &mut String) {
        let mut started = false;
        let mut moved = None;
        let (resolved, help) = self.resolved(d);
        for (kind, label, site) in resolved.events(d) {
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
        if let Some(help) = help { let _ = writeln!(out, "help: {help}"); }
    }

    pub(super) fn json(&self, sm: &SourceMap, d: &Diag, out: &mut String) {
        out.push_str(",\"timeline\":[");
        let mut sep = "";
        let (resolved, help) = self.resolved(d);
        for (kind, _, site) in resolved.events(d) {
            let Some(file) = sm.files.get(site.file.0 as usize) else { continue };
            let (line, col) = file.line_byte_col(site.start);
            let _ = write!(out, "{sep}{{\"kind\":\"{kind}\",\"file\":\"{}\",\"line\":{line},\"col\":{col}}}", json_esc(&file.name));
            sep = ",";
        }
        out.push(']');
        if let Some(help) = help { let _ = write!(out, ",\"help\":\"{}\"", json_esc(help)); }
    }
}

// Check graph evidence before attaching it to an ordinary diagnostic.
impl Timeline {
    // A reassigned view has a distinct declaration and borrow expression.
    pub(crate) fn matches_borrow(&self, ordinary: &Diag, graph: &Diag) -> bool {
        let binding = self.binding.filter(|_| ordinary.origin.is_none()).or(graph.binding);
        ordinary.binding.zip(binding).is_some_and(|(a, b)| same_site(a, b))
    }

    // Named arguments can make two checkers report different owners at the same call.
    pub(crate) fn matches_close(&self, graph: &Self) -> bool {
        if self.conflict.is_some() || self.partial_close != graph.partial_close { return false; }
        self.conditional_close == graph.conditional_close && (!self.conditional_close
            || self.binding.zip(graph.owner).is_some_and(|(a, b)| same_site(a, b)))
    }
}
