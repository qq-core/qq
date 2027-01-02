//! Plan destruction on the same paths that check borrowing and moves.
pub(super) use e123::PendingCleanupNote;
use super::collect::Checker;
use super::fx::{FxMap, NO_TY};
use super::safety_defer::Cleanup;
use super::safety_state::{Dest, OwnerPair, SCtx, State, VarId};
use super::safety_sum::SafetySummaries;
use super::*;

pub(super) const REPLACEMENT_BORROW: &str =
    "replacement value borrows from the record being updated (copy the data into a separate owner that outlives the replacement)";
pub(super) use crate::span::FIELD_MOVE_MSG;

mod e123;
mod temp;

pub(super) fn optional_owner_hint<'a>(
    arena: &Arena, id: ExprId, res: impl Fn(ExprId) -> Option<&'a ExprRes>, types: &TypeArena, modules: &[Module], ty: TyId,
) -> Option<&'static str> {
    let (base, message) = match *arena.get_expr(id).0 {
        Expr::Deref(base) | Expr::Index { base, checked: false, .. } => (base,
            "cannot move this owning optional. For read-only access, use 'p const *?T = &place', \
            then read the payload inside 'if value = *p:'"),
        Expr::Index { base, checked: true, .. } => (base, "cannot move an owning value out of checked indexing. Check the bounds first, then borrow the element with '&a[i]'"),
        Expr::Field { base, .. } if matches!(res(id),
            Some(ExprRes::FieldAccess(s, _)) if !types.structs[s.0 as usize].packed) => (base,
            "cannot move this owning optional. Import 'std/opt'. \
            Use 'opt.take(&obj.field)' to move it or 'opt.as_ref(&obj.field)' to borrow it"),
        // Taking a packed field's address can require 'mem'.
        Expr::Field { base, .. } if matches!(res(id), Some(ExprRes::FieldAccess(..))) => (base,
            "cannot move this owning optional. For read-only access, bind a const pointer to the record \
            ('p const *Record'), then use 'if value = p.field:'"),
        _ => return None,
    };
    if !matches!(arena.get_expr(base).0, Expr::Ident(_)) || !matches!(res(base), Some(ExprRes::Local(_) | ExprRes::Capture(..))) { return None; }
    let inner = types.unwrap_opt(ty)?;
    (!super::safety::thread::has_interior_mut(types, modules, inner, &mut Vec::new())).then_some(message)
}

pub(crate) fn borrowed_format(arena: &Arena, id: ExprId) -> Option<ExprId> {
    let Expr::AddrOf(src) = *arena.get_expr(id).0 else { return None };
    matches!(arena.get_expr(src).0, Expr::FStr(_)).then_some(src)
}

// A merged state can contain both possibilities. Never infer liveness by
// negating the may-have-moved bit used to reject reads.
pub(crate) const LIVE: u8 = 1;
pub(super) const DEAD: u8 = 2;

pub(crate) type Arm = (ExprId, usize);

#[derive(Clone, Copy, Hash, PartialEq, Eq, Debug)]
pub(crate) enum Binding {
    Param(FnId, usize),
    Post(FnId),
    Cond(ExprId),
    Catch(Arm),
    Payload(Arm, usize),
    Scrutinee(Arm),
    Ignored(Arm, usize, usize),
    Local(StmtId, usize),
}

#[derive(Clone, Copy)]
pub(crate) struct Owner {
    pub caller: FnId,
    pub span: Span,
    pub ty: TyId,
    pub method: Option<FnId>,
    pub armed: bool,
    pub exits: u8,
    pub flag: bool,
    // An early return inside trust still closes outer locals in their declaration scope.
    scope_trusted: bool,
    // Only live closes contribute, including replacements before the final move.
    pub trusted: bool,
    field_site: Option<FieldSite>,
}

#[derive(Clone, Copy)]
struct FieldSite {
    first: u32,
    untrusted: u32,
    target: ExprId,
}

impl Owner {
    pub(super) fn new(caller: FnId, span: Span, ty: TyId) -> Self {
        Self { caller, span, ty, method: None, armed: true, exits: 0, flag: false, scope_trusted: false, trusted: true, field_site: None }
    }

    // Defer runs at scope exit in reverse order. Compare the cleanup walk's
    // ranks, even when a back edge makes an earlier write live on a later visit.
    pub(super) fn live_field(&mut self, arena: &Arena, target: ExprId, rank: u32, trusted: bool) {
        let site = self.field_site.get_or_insert(FieldSite { first: u32::MAX, untrusted: u32::MAX, target });
        if rank < site.first {
            site.first = rank;
            self.span = arena.get_expr(target).1;
        }
        if !trusted && rank < site.untrusted {
            site.untrusted = rank;
            site.target = target;
        }
        self.trusted &= trusted;
    }

    pub(super) fn field_origin(&self, arena: &Arena, mem: bool) -> Option<(u32, Span)> {
        let site = self.field_site?;
        Some(if mem { (site.untrusted, arena.get_expr(site.target).1) } else { (site.first, self.span) })
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Temp { Pending, ArgGuard, Deref, Discard }

#[derive(Clone, Copy)]
pub(crate) enum FieldUse { Copy, Receiver }

#[derive(Default)]
pub(crate) struct Plans {
    pub owners: Vec<Owner>,
    // Skip the implicit postcondition before cleanup when every result exits explicitly.
    pub(super) postcondition_exits: super::fx::FxSet<FnId>,
    pub(super) catch_types: FxMap<Arm, TyId>,
    pub(super) discarded: FxMap<ExprId, Vec<(Option<usize>, FnId)>>,
    pub temps: FxMap<ExprId, (FnId, Temp)>,
    pub field_uses: FxMap<ExprId, FieldUse>,
    pub frame_slots: FxMap<FnId, Vec<TyId>>,
    pub by_site: FxMap<Binding, usize>,
    pub arm_moves: FxMap<Arm, usize>,
    pub changes: FxMap<ExprId, Vec<(usize, bool)>>,
    pub fields: FxMap<usize, Vec<(usize, usize)>>,
    pub writes: FxMap<Binding, (usize, u8)>,
    pub mutations: FxMap<StmtId, usize>,
    // A discarded payload has no local owner to carry its cleanup into the caller summary.
    pub(super) discard_calls: Vec<(FnId, FnId)>,
}

#[derive(Default)]
pub(super) struct Locals {
    pub caller: Option<FnId>,
    contract: Option<(ExprId, Span, bool)>,
    pub allowed_addr: Option<ExprId>,
    pub bindings: Vec<Cleanup>,
    pub ids: FxMap<VarId, usize>,
    post_reads: Vec<(VarId, String, ExprId)>,
    pub pointees: FxMap<VarId, VarId>,
    pub guard_views: Vec<(VarId, VarId)>,
    pub string_records: FxMap<VarId, VarId>,
    pub wrapper_slots: FxMap<VarId, (usize, VarId)>,
    pub proof_uses: usize,
    pub owner_walk: (std::cell::Cell<bool>, std::cell::RefCell<FxMap<ExprId, OwnerPair>>),
    pub born: Vec<u32>,
    pub lseq: u32,
    pub cloop: u32,
    pub conditional: bool,
    pub arm: Option<Arm>,
    argument: Option<ExprId>,
    pending: Vec<VarId>,
    field_order: FxMap<StmtId, u32>,
}

mod plans;

mod post;

impl Checker<'_> {
    pub(super) fn report_field_move(&mut self, sc: &mut SCtx, id: ExprId, span: Span) {
        // A separate type error can prevent graph enrichment for the whole file.
        if let Some(i) = self.emit_traced(sc, id, span, FIELD_MOVE_MSG.into())
            && !self.seen_e114.contains(&id.0)
            && let Some(t) = self.diags.items[i].timeline.as_mut()
        {
            t.moved = Some(span);
        }
    }

    pub(super) fn try_take_local(&mut self, sc: &mut SCtx, st: &mut State, v: VarId, id: ExprId) -> bool {
        if self.consumes_parameter(sc, v, false) { return false; }
        let Some(state) = st.live.get_mut(&v) else { return true };
        if let Some(arm) = sc.auto.arm {
            *state = DEAD;
            self.drops.implicit.arm_moves.insert(arm, sc.auto.ids[&v]);
        } else if sc.auto.argument == Some(id) {
            sc.auto.pending.push(v);
        } else {
            self.drops.implicit.disarm(sc, st, v, id);
        }
        true
    }

    pub(super) fn safety_expr(&mut self, arena: &Arena, id: ExprId, sum: &SafetySummaries, sc: &mut SCtx, st: &mut State, dest: Dest) -> bool {
        let escapes = self.safety_expr_proj(arena, id, sum, sc, st, dest, 0);
        if dest.discards() { self.invalidate_discard(arena, (id, None), sum, sc, st); }
        escapes
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn safety_expr_proj(&mut self, arena: &Arena, id: ExprId, sum: &SafetySummaries, sc: &mut SCtx, st: &mut State, dest: Dest, proj: u8) -> bool {
        if matches!(sc.auto.contract, Some((_, _, true))) && !st.diverged && dest != Dest::Place {
            self.record_post_read(arena, id, sc, proj);
        }
        // Plan at the producer. An optional test can select a fresh value on
        // one branch and a borrowed place on the other.
        let discard = dest.discards() && sum.is_owning_expr(&self.types, &self.expr_ty, id)
            && (self.produces_owner(arena, id) || (dest == Dest::Discard && self.is_local_expr(id)));
        if discard {
            self.check_temp_cleanup(arena, sc, st, sum, id);
            self.drop_temp(arena, sc, id, sc.in_trust, Temp::Discard);
        }
        let many = match arena.get_expr(id).0 {
            Expr::Call { args, .. } => args.len() > 1,
            Expr::StructLit { fields, .. } => fields.len() > 1,
            Expr::ArrayLit(items) => items.len() > 1,
            _ => false,
        };
        let pending = matches!(self.drops.implicit.temps.get(&id), Some((_, Temp::Pending)));
        if !many && !discard && !pending { return self.read_expr(arena, id, sum, sc, st, dest, proj); }
        let depth = sc.cleanups.last().map_or(0, Vec::len);
        let mark = sc.auto.pending.len();
        let result = self.read_expr(arena, id, sum, sc, st, dest, proj);
        while sc.auto.pending.len() > mark {
            let v = sc.auto.pending.pop().unwrap();
            self.drops.implicit.disarm(sc, st, v, id);
        }
        if let Some(scope) = sc.cleanups.last_mut() { scope.truncate(depth); }
        if pending && !st.diverged { self.check_temp_cleanup(arena, sc, st, sum, id); }
        if discard { self.invalidate_temp(arena, id, sum, sc, st); }
        result
    }

    // Only a later operand can strand a completed rvalue. Named sources keep
    // their lexical guard until dispatch, and a failing producer owns no value.
    pub(super) fn operand(&mut self, arena: &Arena, id: ExprId, sum: &SafetySummaries, sc: &mut SCtx, st: &mut State, later: bool) -> bool {
        if !later || !sum.is_owning_expr(&self.types, &self.expr_ty, id) {
            return self.safety_expr(arena, id, sum, sc, st, Dest::Move);
        }
        let source = super::safety_util::peel_casts(arena, id);
        if matches!(arena.get_expr(source).0, Expr::Ident(_)) {
            let prev = sc.auto.argument.replace(source);
            let escapes = self.safety_expr(arena, id, sum, sc, st, Dest::Move);
            sc.auto.argument = prev;
            return escapes;
        }
        let escapes = self.safety_expr(arena, id, sum, sc, st, Dest::Move);
        if !matches!(arena.get_expr(source).0, Expr::None)
            && !matches!(self.expr_res.get(&source), Some(ExprRes::FStr { mode, .. }) if *mode != FStrMode::Owned)
            && let Some(scope) = sc.cleanups.last_mut() {
            scope.push(Cleanup::Pending(id, sc.in_trust));
        }
        escapes
    }

    pub(super) fn produces_owner(&self, arena: &Arena, id: ExprId) -> bool {
        matches!(arena.get_expr(id).0, Expr::Call { .. } | Expr::ArrayLit(_) | Expr::StructLit { .. } | Expr::FStr(_))
            || matches!(self.expr_res.get(&id), Some(ExprRes::EnumVal(..)))
    }

    pub(super) fn bind_condition(
        &mut self, arena: &Arena, id: ExprId, (name, esc, alias): (&str, bool, bool),
        sum: &SafetySummaries, sc: &mut SCtx, st: &mut State,
    ) -> VarId {
        let ty = self.expr_ty[id.0 as usize];
        // Resolve the source before shadowing it in "if x=x".
        let mut owners = self.expr_owners(arena, id, sum, sc, st);
        let guard = self.guard_binding(arena, sum, sc, st, id, true);
        let var = sc.intern_vid((4, id.0), name);
        sc.bind_guard(var, guard);
        sc.splits.set_depth(var, sc.splits.depth + 1);
        self.bind_string_child(sum, sc, var, id);
        let inner_ty = if ty == NO_TY { None } else { self.types.unwrap_opt(ty) };
        let payload = inner_ty.filter(|&inner| sum.is_move_ty(&self.types, inner));
        let mut view = owners.0.iter().copied().find(|&root|
            owners.1.is_empty() && self.cursor_view(arena, id, root, sum, sc));
        if let Some(inner) = payload && let Expr::Deref(p) | Expr::Field { base: p, .. } = *arena.get_expr(id).0
            && self.is_ty(p, |t| matches!(t, Ty::Ptr { is_const: true, .. })) {
            if !sc.in_trust && !sc.fn_has_mem
                && super::safety::thread::has_interior_mut(&self.types, self.mod_meta(), inner, &mut Vec::new())
            {
                self.emit_e123(sc, id, arena.get_expr(id).1, "cannot borrow interior-mutable payload by value through pointer".into());
            }
            let field = matches!(arena.get_expr(id).0, Expr::Field { .. });
            if field || owners.0.is_empty() {
                self.collect_place_owners(arena, id, sum, sc, st, &mut owners.0);
            }
            if field && !self.is_escape_expr_ty(id)
                && let Some(ExprRes::Local(n)) = self.expr_res.get(&p) && let Some(v) = sc.lookup(n)
                && let Some((root, _)) = self.close_pointee(sc, st, v, self.expr_ty[p.0 as usize])
                && owners.0.contains(&root) { view = Some(root); }
            sc.match_owners.push((var, true));
        } else {
            if let Some(inner) = payload {
                if let Some(hint) = optional_owner_hint(arena, id, |id| self.expr_res.get(&id), &self.types, self.mod_meta(), ty) {
                    self.emit_e123(sc, id, arena.get_expr(id).1, hint.into());
                } else { self.consume_place(arena, id, sum, sc, st); }
                self.track_local(sc, st, sum, Binding::Cond(id), var, inner, arena.get_expr(id).1, true);
            }
        }
        sc.scopes.last_mut().unwrap().insert(name.to_string(), var);
        st.bind(var, esc, alias, owners);
        if payload.is_none() && let Some(inner) = inner_ty
            && (matches!(self.types.get(inner), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Iface(_) | Ty::Closure { .. }) || self.is_wrapper_target(inner)) {
            self.mark_inherited(arena, var, id, sum, sc, st);
        }
        if let Some(root) = view { st.fields.insert((var, root), super::safety::cursor::VIEW); }
        self.intra_record_local(arena, var, id, sum, sc, st);
        var
    }

    // The parent remains armed. A field needs its own effect edge even when
    // the caller returns the whole record and never closes its other fields.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn replace_field(&mut self, arena: &Arena, sid: StmtId, target: ExprId, reinit: bool,
                                own: &OwnerPair, sum: &SafetySummaries, sc: &mut SCtx, st: &mut State) {
        let Some((v, idx)) = self.replacement_slot(arena, sid, target, sc, st, reinit) else { return };
        if self.consumes_parameter(sc, v, true) { return; }
        let ty = self.expr_ty[target.0 as usize];
        let span = arena.get_stmt(sid).1;
        let bits = if !reinit { LIVE } else {
            let (Expr::Field { name, .. } | Expr::Ident(name)) = arena.get_expr(target).0 else { return };
            let field = format!(".{name}");
            let mut bits = 0;
            for ((root, path), closed) in &st.closed_paths {
                if *root != v || !super::safety_state::paths_overlap(&field, path) { continue; }
                if path != &field { bits = 0; break; }
                bits = if closed.maybe { LIVE | DEAD } else { DEAD };
            }
            if bits == 0 {
                self.emit_e123(sc, target, span, "cannot replace a field with a closed subfield".into());
                return;
            }
            bits
        };
        let next = sc.auto.field_order.len() as u32;
        let rank = *sc.auto.field_order.entry(sid).or_insert(next);
        if bits & LIVE != 0 {
            self.check_cleanup_borrow(arena, sc, st, v, ty, target, span, sum, false);
            if own.0.contains(&v) || own.1.contains(&v) {
                self.emit_e130(sc, target.0, span, REPLACEMENT_BORROW.into(), None, None);
            }
            if self.drops.implicit.owners[idx].method.is_none() {
                let method = self.lookup_close_fn(arena, ty, span, true);
                self.drops.implicit.owners[idx].method = method;
            }
            self.drops.implicit.owners[idx].live_field(arena, target, rank, sc.in_trust);
            self.invalidate_drop(sc, st, sum, idx, target.0, span);
        }
        let plan = &mut self.drops.implicit;
        let entry = plan.writes.entry(Binding::Local(sid, 0)).or_insert((idx, 0));
        entry.1 |= bits;
        plan.owners[idx].flag |= entry.1 == (LIVE | DEAD);
    }

    pub(super) fn close_field(&mut self, sc: &mut SCtx, v: VarId, path: &str, id: ExprId, span: Span) {
        let Some(&parent) = sc.auto.ids.get(&v) else { return };
        let Some(field) = path.strip_prefix('.').and_then(|nm| self.field_slot(parent, nm)) else { return };
        if sc.auto.conditional {
            self.emit_conditional_close(sc, v, id, span, "helper may leave an owning field only conditionally closed".into());
        }
        self.drops.implicit.record(id, field, false);
    }

    pub(super) fn drop_local(&mut self, arena: &Arena, sc: &mut SCtx, st: &mut State, sum: &SafetySummaries,
                             v: VarId, replace: Option<Binding>) {
        if replace.is_some() {
            if self.consumes_parameter(sc, v, true) { return; }
            sc.auto.pointees.remove(&v);
            sc.forget_views(st, v);
        }
        let Some(bits) = st.live.remove(&v) else { return };
        let idx = sc.auto.ids[&v];
        let plans = &mut self.drops.implicit;
        let owner = &mut plans.owners[idx];
        if let Some(site) = replace {
            if let Some(slot) = st.first.get_mut(&v) { *slot = (u64::MAX, u64::MAX); }
            let write = plans.writes.entry(site).or_insert((idx, 0));
            write.1 |= bits;
            owner.flag |= write.1 == (LIVE | DEAD);
            st.live.insert(v, LIVE);
        } else {
            owner.exits |= bits;
            owner.flag |= owner.exits == (LIVE | DEAD);
        }
        if bits & LIVE == 0 { return; }
        owner.trusted &= if replace.is_some() { sc.in_trust } else { owner.scope_trusted };
        let (ty, span) = (owner.ty, owner.span);
        let id = ExprId(v | (1 << 28));
        if owner.method.is_none() {
            let Some(method) = self.lookup_close_fn(arena, ty, span, true) else { return };
            self.drops.implicit.owners[idx].method = Some(method);
        }
        if self.partial_drop(st, v, "", ty) || (self.explicit_close(ty) && st.closed_paths.keys().any(|(p, _)| *p == v)) {
            let msg = format!("cannot implicitly close '{}' with a closed field", sc.name_of(v));
            if let Some(i) = self.emit_traced(sc, id, span, msg) {
                let row = &mut self.diags.items[i];
                row.origin = e123::close_site(sc, st, v);
                if let Some(t) = &mut row.timeline { t.partial_close = true; }
            }
        }
        self.check_cleanup_borrow(arena, sc, st, v, ty, id, span, sum, true);
        self.invalidate_drop(sc, st, sum, idx, id.0, span);
        if replace.is_none() {
            let active = std::mem::take(&mut sc.iter_owners);
            // The declaration identifies the owner but does not perform the close.
            self.invalidate_field(sc, st, (v, None), None, id.0, span, None, true, None);
            sc.iter_owners = active;
            self.invalidate_arena_owner(st, v, None, None);
            st.closed.insert(v);
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn close_argument(&mut self, arena: &Arena, id: ExprId, arg: ExprId, fid: FnId, slot: usize,
                                  span: Span, sum: &SafetySummaries, sc: &mut SCtx, st: &mut State) {
        let old = std::mem::replace(&mut sc.auto.conditional, !sum.must_close_slot(fid, slot));
        self.close_target(arena, id, arg, span, sum, sc, st, "close");
        sc.auto.conditional = old;
    }

    // A first call to a generic close method can itself create new owners.
    // Only process newly appended bodies; never charge a pure ownership transfer.
    pub(super) fn complete_drops(&mut self, arena: &mut Arena, ctx: &mut super::fx::FnCtx) {
        let global_temps = self.drops.implicit.temps.clone();
        let mut indirect = false;
        let mut start = 0;
        while start < self.fn_bodies.len() || start == 0 {
            let end = self.fn_bodies.len();
            self.materialize_owned(arena);
            let sum = self.compute_summaries(arena);
            indirect |= sum.indirect_close;
            indirect |= self.check_safety(arena, start, sum);
            if end == self.fn_bodies.len() { break; }
            if !self.infer_close_suffix(arena, ctx, end) { return; }
            start = end;
        }
        // Link implicit drops before re-running safety so cleanup effects propagate first.
        let drop_state = self.link_implicit_drops();
        let e130_only = self.diags.items.iter().filter(|d| d.level == crate::span::Level::Error).all(|d| d.code == "E130");
        if (indirect || drop_state) && !self.drops.implicit.owners.is_empty() && e130_only {
            self.diags.items.retain(|d| d.level != crate::span::Level::Error || d.code != "E130");
            let sum = self.compute_summaries(arena);
            let plans = &mut self.drops.implicit;
            *plans = Plans {
                postcondition_exits: std::mem::take(&mut plans.postcondition_exits),
                catch_types: std::mem::take(&mut plans.catch_types),
                discarded: std::mem::take(&mut plans.discarded),
                temps: global_temps,
                discard_calls: std::mem::take(&mut plans.discard_calls),
                ..Plans::default()
            };
            let warn_leaks = std::mem::take(&mut self.warn_leaks); // The first pass reported each projection.
            self.check_safety(arena, 0, sum);
            self.warn_leaks = warn_leaks;
        }
    }

    pub(super) fn infer_close_suffix(
        &mut self, arena: &mut Arena, ctx: &mut super::fx::FnCtx, mut start: usize,
    ) -> bool {
        self.flush_pending_mono(arena);
        // Registering an adapter can specialize cleanup during reporting.
        while start < self.fn_bodies.len() {
            if let Err(span) = self.infer_bodies(arena, ctx, start) {
                self.diags.error("E116", span, "type inference did not converge, add an explicit type");
                return false;
            }
            self.propagate_effects();
            let end = self.fn_bodies.len();
            self.report_body_range(arena, ctx, start, end);
            start = end;
        }
        self.normalize_call_casts(arena, ctx);
        true
    }

    pub(super) fn link_implicit_drops(&mut self) -> bool {
        let (mut needed, mut drop_state) = (self.has_erased_cleanup(), false);
        for i in 0..self.drops.implicit.owners.len() {
            let owner = self.drops.implicit.owners[i];
            let Some(method) = owner.method else { continue };
            if let Some(msg) = self.invalid_close(method) { self.diags.error("E116", owner.span, msg); }
            self.link_caller(owner.caller, method);
            let edge = (method.0 as usize, owner.trusted, super::effects::EdgeKind::TypeDependent);
            let edges = &mut self.eff_callees[owner.caller.0 as usize];
            if !edges.contains(&edge) { edges.push(edge); }
            drop_state |= (self.fns[method.0 as usize].effective_effects().0 & Effects::STATE.0) != 0;
            needed = true;
        }
        if needed { self.propagate_effects(); }
        drop_state
    }
}

mod local;
