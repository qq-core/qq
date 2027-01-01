mod effects;
mod replacement;
use super::{Checker, Cleanup, ExprId, SCtx, Span, State, VarId};
use crate::ast::{Decl, Module};
use crate::span::EffectOrigin;

impl super::FnSig {
    pub(in crate::check) fn parameter_site(&self, modules: &[Module], index: usize) -> Option<Span> {
        let name = &self.params.get(index)?.0;
        modules[self.module].decls.iter().find_map(|d| match d {
            Decl::Fn(f) if f.span == self.span => f.params.get(index).filter(|p| &p.name == name).map(|p| p.span),
            _ => None,
        })
    }
}

pub(super) fn close_site(sc: &SCtx, st: &State, owner: VarId) -> Option<EffectOrigin> {
    let mut closed = st.closed_paths.iter().filter(|((root, _), _)| *root == owner);
    let ((_, path), entry) = closed.next()?;
    if entry.maybe || closed.next().is_some() { return None; }
    let field = path.strip_prefix('.')?;
    if field.is_empty() || field.contains(['.', '[', ']']) { return None; }
    let name = sc.name_of(owner);
    Some(EffectOrigin {
        span: entry.site?,
        reason: format!("This call closes '{name}{path}'. Leave it live for cleanup of '{name}'."),
        chain: Vec::new(),
    })
}

impl Checker<'_> {
    // A more specific error on this call can already have claimed its diagnostic.
    pub(super) fn emit_traced(&mut self, sc: &mut SCtx, id: ExprId, span: Span, msg: String) -> Option<usize> {
        let next = self.diags.items.len();
        self.emit_e123(sc, id, span, msg);
        (self.diags.items.len() > next).then_some(next)
    }

    pub(in crate::check) fn result_closed(
        &mut self, arena: &crate::ast::Arena, sc: &mut SCtx, eid: ExprId, span: Span, v: VarId, from: usize,
    ) {
        let name = sc.name_of(v);
        let named = name != "?" && !name.contains('$');
        let msg = if named { format!("this result may depend on '{name}' after scope cleanup") }
            else { "this result may depend on a local value after scope cleanup".into() };
        let Some(i) = self.emit_traced(sc, ExprId(eid.0 | (1 << 28)), span, msg) else { return };
        // A reassignment can change the owner without changing the declaration.
        let binding = if named { self.view_site(arena, sc, v) } else { None };
        let row = &mut self.diags.items[i];
        row.close_help = Some(crate::span::CloseHelp::Result);
        row.origin = binding.map(|span| EffectOrigin { span, reason: "binding declared here".into(), chain: Vec::new() });
        let Some(t) = row.timeline.as_mut() else { return };
        t.conflict = Some(span);
        // Only name a unique, unconditional close of this entire dependency.
        let mut schedule = Schedule::default();
        for c in sc.cleanups[from..].iter().flatten() {
            match c {
                Cleanup::Raii { targets, span, .. }
                    if matches!(targets.as_slice(), [(id, path)] if *id == v && path.is_empty()) => schedule.add(*span, true),
                Cleanup::Defer { managed, span, .. }
                    if managed.iter().any(|r| r.vid == v && r.whole && r.must) => schedule.add(*span, true),
                _ => {}
            }
        }
        t.cleanup = schedule.site(true);
    }

    pub(in crate::check) fn check_managed_rebind(
        &mut self, sc: &mut SCtx, st: &State, (v, name): (VarId, &str),
        site: (ExprId, Span), tuple: bool,
    ) {
        let target = if st.raii.contains(&v) { CleanupTarget::Use }
            else if st.deferred.contains(&v) { CleanupTarget::Binding }
            else { return };
        let msg = format!("cannot reassign '{name}' while managed by 'use'/'defer'");
        self.emit_cleanup_conflict(sc, site, (v, target), msg, !tuple);
    }

    pub(in crate::check) fn emit_deferred_store<'a>(
        &mut self, sc: &mut SCtx, (v, path): (VarId, &str),
        site: (ExprId, Span), pins: impl Iterator<Item = &'a String>,
    ) {
        let pins: Vec<_> = pins.map(|p| (p.clone(), Schedule::default())).collect();
        if pins.is_empty() { return; }
        let name = sc.name_of(v);
        let msg = format!("cannot reassign '{name}{path}' while managed by 'use'/'defer'");
        self.emit_cleanup_conflict(sc, site, (v, CleanupTarget::Pins(pins)), msg, true);
    }

    pub(in crate::check) fn use_close(
        &mut self, sc: &mut SCtx, (id, span, kind): (ExprId, Span, &str), v: VarId,
    ) {
        let name = sc.name_of(v);
        let msg = format!("cannot manually {kind} 'use' variable '{name}' (closed automatically at scope exit)");
        self.emit_cleanup_conflict(sc, (id, span), (v, CleanupTarget::Use), msg, false);
    }

    pub(in crate::check) fn deferred_close(
        &mut self, sc: &mut SCtx, (id, span, kind): (ExprId, Span, &str), (v, path): (VarId, &str),
    ) {
        let name = sc.name_of(v);
        let msg = format!("cannot manually {kind} '{name}{path}' (already scheduled in 'defer')");
        self.emit_cleanup_conflict(sc, (id, span), (v, CleanupTarget::Close(path.into())), msg, false);
    }

    fn emit_cleanup_conflict(
        &mut self, sc: &mut SCtx, (id, span): (ExprId, Span), (vid, target): (VarId, CleanupTarget),
        msg: String, store: bool,
    ) {
        let Some(diag) = self.emit_traced(sc, id, span, msg) else { return };
        let Some(t) = self.diags.items[diag].timeline.as_mut() else { return };
        t.conflict = Some(span);
        let mut note = PendingCleanupNote::new(diag, vid, target);
        note.store = store && (sc.defer_base == 0 || matches!(note.target, CleanupTarget::Pins(_)));
        self.note_cleanup(sc, note);
    }

    pub(in crate::check) fn report_managed_move(
        &mut self, (id, span): (ExprId, Span), sc: &mut SCtx, vid: VarId, raii: bool, deferred: bool,
    ) {
        let name = sc.name_of(vid);
        let msg = if raii && deferred {
            format!("cannot move '{name}' with both 'use' and 'defer' scheduled (remove both to transfer ownership)")
        } else if deferred {
            format!("cannot move '{name}' while a 'defer' needs it (borrow it or let the new owner handle cleanup)")
        } else {
            format!("cannot move '{name}' from a 'use' binding (bind without 'use' to transfer ownership)")
        };
        if let Some(diag) = self.emit_traced(sc, id, span, msg) {
            let target = if deferred { CleanupTarget::Binding } else { CleanupTarget::Use };
            self.note_cleanup(sc, PendingCleanupNote::new(diag, vid, target));
        }
    }

    fn note_cleanup(&mut self, sc: &mut SCtx, mut note: PendingCleanupNote) {
        note.observe(sc.cleanups[sc.defer_base..].iter().flatten().rev());
        if sc.defer_base == 0 { note.emit(self); } else { sc.pending_cleanup_notes.push(note); }
    }

    pub(in crate::check) fn finish_cleanup_notes(
        &mut self, sc: &mut SCtx, mark: usize, frame: usize, pending: &[Cleanup],
    ) {
        // Frames after this one have already run on this exit. The enclosing
        // defer will supply its own pending entries when control returns.
        for note in &mut sc.pending_cleanup_notes[mark..] {
            let outer = sc.cleanups[sc.defer_base..frame].iter().flatten().rev();
            note.observe(pending.iter().rev().chain(outer));
        }
        if sc.defer_base == 0 {
            for note in sc.pending_cleanup_notes.drain(mark..) { note.emit(self); }
        }
    }

    pub(in crate::check) fn emit_conditional_close(
        &mut self, sc: &mut SCtx, owner: VarId, id: ExprId, span: Span, msg: String,
    ) {
        if let Some(i) = self.emit_traced(sc, id, span, msg)
            && let Some(t) = self.diags.items[i].timeline.as_mut()
        {
            t.conditional_close = true;
            t.binding = if sc.params.contains_key(&owner) {
                sc.auto.caller.and_then(|f| {
                    let sig = &self.fns[f.0 as usize];
                    let i = (0..sig.params.len()).find(|&i| sc.decl_vids.get(&(0, i as u32 + 1)) == Some(&owner))?;
                    sig.parameter_site(self.modules, i)
                })
            } else {
                sc.auto.ids.get(&owner).map(|&slot| self.drops.implicit.owners[slot].span)
            };
        }
    }
}

// Prefer an unconditional close. A single conditional registration
// can still explain why the checker pins this binding.
#[derive(Default)]
struct Schedule {
    direct: Option<Span>, conditional: Option<Span>, repeated: bool, uncertain: bool,
}

impl Schedule {
    fn add(&mut self, span: Span, must: bool) {
        if must {
            self.repeated |= self.direct.replace(span).is_some_and(|s| s != span);
        } else {
            self.uncertain |= self.conditional.replace(span).is_some_and(|s| s != span);
        }
    }

    fn site(&self, close: bool) -> Option<Span> {
        if close && self.repeated { return None; }
        self.direct.or(self.conditional.filter(|_| !self.uncertain))
    }
}

enum CleanupTarget { Use, Binding, Pins(Vec<(String, Schedule)>), Close(String) }

pub(in crate::check) struct PendingCleanupNote {
    diag: usize, vid: VarId, target: CleanupTarget, schedule: Schedule, owns: bool,
    store: bool, active: usize, direct: bool,
}

impl PendingCleanupNote {
    fn new(diag: usize, vid: VarId, target: CleanupTarget) -> Self {
        Self { diag, vid, target, schedule: Schedule::default(), owns: false, store: false, active: 0, direct: true }
    }

    fn observe<'a>(&mut self, items: impl Iterator<Item = &'a Cleanup>) {
        let v = self.vid;
        for item in items {
            if matches!(self.target, CleanupTarget::Use) {
                if let Cleanup::Raii { bind_vid, span, targets, .. } = item && *bind_vid == v {
                    self.schedule.add(*span, true);
                    self.owns = targets.is_empty();
                }
                continue;
            }
            let Cleanup::Defer { span, direct, managed, managed_paths, .. } = item else { continue };
            let span = *span;
            self.active += 1;
            self.direct &= *direct;
            // Visit in execution order. The oldest pin holds until the end.
            match &mut self.target {
                CleanupTarget::Use => unreachable!(),
                CleanupTarget::Binding => {
                    for r in managed { if r.vid == v { self.schedule.add(span, r.must); } }
                }
                CleanupTarget::Pins(pins) => for (path, schedule) in pins {
                    for p in managed_paths {
                        if p.slot.0 == v && *path == p.slot.1 { schedule.add(span, p.must); }
                    }
                },
                CleanupTarget::Close(path) => {
                    // A pointer can pin a borrowed record without closing every field.
                    for r in managed {
                        if r.vid == v && (path.is_empty() || r.whole) { self.schedule.add(span, r.must); }
                    }
                    for p in managed_paths {
                        if p.slot.0 == v && crate::check::safety_state::paths_overlap(&p.slot.1, path) {
                            self.schedule.add(span, p.must);
                        }
                    }
                }
            }
        }
    }

    fn emit(self, checker: &mut Checker<'_>) {
        let row = &mut checker.diags.items[self.diag];
        let site = if let CleanupTarget::Pins(pins) = &self.target {
            let first = pins.first().and_then(|p| p.1.site(false));
            if pins.iter().any(|p| p.1.site(false) != first) {
                // Only a sequence of direct calls can use graph execution order.
                if self.store && self.direct && let Some(t) = &mut row.timeline { t.conflict = None; }
                return;
            }
            first
        } else { self.schedule.site(matches!(self.target, CleanupTarget::Close(_))) };
        let Some(span) = site else { return };
        if let Some(t) = row.timeline.as_mut() && t.conflict.is_some() {
            t.cleanup = Some(span);
            // A scalar store with one registration identifies the graph slot.
            if self.store && self.active == 1 { t.conflict = None; }
            if self.owns { t.owner = Some(span); }
        } else {
            row.origin = Some(EffectOrigin { span, reason: "cleanup scheduled here".into(), chain: Vec::new() });
        }
    }
}
