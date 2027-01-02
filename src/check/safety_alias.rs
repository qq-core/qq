//! E132 checks across independent operands of a call, record or array.
mod fields;
mod mutations;
mod ranges;
mod sites;
mod slices;
pub(super) use fields::std_container_ext_mut_ptr;
pub(super) use ranges::{Bound, Range, SplitState, Splits, Writer};

use super::collect::Checker;
use super::fx::{FxSet, NO_TY};
use super::safety_borrow::{PlaceBorrow, PlaceKey};
use super::safety_state::{OwnerPair, ROW_TABLE, SCtx, SLICE_PARAM, State, VarId, paths_overlap};
use super::safety_sum::SafetySummaries;
use super::safety_util::contains_mut_ptr;
use super::*;

type Inputs<'a> = (&'a Arena, &'a SafetySummaries, &'a State);

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Access { Shared, Exclusive, Transfer }

impl Access {
    fn conflicts(self, other: Self) -> bool { self != other || self == Self::Exclusive }
}

#[derive(Clone, Copy)]
enum AliasPair {
    Direct(usize, usize),
    IndexedRead(usize, usize),
    ReservedCall,
}

#[derive(Default)]
pub(super) struct Operand {
    pub(super) borrows: Vec<PlaceBorrow>,
    mutations: Vec<PlaceBorrow>,
    reads: Vec<PlaceKey>,
    arenas: Vec<PlaceKey>,
    loop_writer: Option<ExprId>,
    arena_slot: bool,
    pub(super) call_global: bool,
}

// Matching '#descriptor' keys already have exact index paths. Different
// descriptors can have different offsets into the very same backing array.
fn alias_overlap(a: &str, b: &str) -> bool {
    if a.starts_with('#') || b.starts_with('#') { a != b } else { paths_overlap(a, b) }
}

impl Operand {
    pub(super) const GLOBAL_LABEL: &str = "global state";
    fn first_conflict(&self, root: &str, path: &str, access: Access) -> Option<&PlaceBorrow> {
        // Two moves of the same local are already diagnosed as E123.
        let mut rows = self.borrows.iter().filter(|(r, _, p, k)|
            k.conflicts(access) && super::safety::globals::root_matches(root, r) && alias_overlap(path, p));
        if root.starts_with("@g") { rows.min_by_key(|(_, n, ..)| (n == Self::GLOBAL_LABEL, n)) } else { rows.next() }
    }

    fn conflicts(&self, root: &str, path: &str, access: Access) -> bool {
        self.first_conflict(root, path, access).is_some()
    }

    fn stable_owner_name<'a>(&'a self, peer: &'a Self, (sc, st): (&SCtx, &State),
        first: &'a PlaceBorrow, other: &PlaceBorrow, writer: Option<VarId>) -> &'a str {
        let (root, name, _, _) = first;
        let ordinary_local = |r: &str| r.strip_prefix('#').and_then(|r| r.parse::<VarId>().ok())
            .filter(|&v| (v as usize) < sc.vid_name.len() && sc.self_vid != Some(v));
        if let Some(v) = writer && sc.iter_conflict(v, None, None) && let Some((_, n, ..)) = self.borrows.iter()
            .find(|(r, _, p, k)| ordinary_local(r) == Some(v) && peer.conflicts(r, p, *k)) { return n; }
        let mixed = other.0 != *root || self.borrows.iter().chain(&peer.borrows)
            .any(|(r, _, p, _)| !p.is_empty() || ordinary_local(r).is_none());
        self.borrows.iter().filter_map(|(r, n, p, k)| {
            let (_, m, ..) = peer.first_conflict(r, p, *k)?;
            let Some(v) = ordinary_local(r) else {
                return Some((2 + u8::from(n == m && n == Self::GLOBAL_LABEL), n != m, if n == Self::GLOBAL_LABEL { m } else { n }));
            };
            let view = st.borrows.get(&v).is_some_and(|owners| owners.iter().any(|&owner| owner != v));
            (sc.lookup(n) == Some(v)).then_some((u8::from(view != mixed), !mixed && view && r != root, n))
        }).min().map_or(name, |(_, _, n)| n)
    }
}

pub(super) fn literal(arena: &Arena, id: ExprId) -> bool {
    matches!(arena.get_expr(id).0,
        Expr::Int(_) | Expr::Bool(_) | Expr::Str(_) | Expr::Float(_) | Expr::Char(_) | Expr::None)
}

impl Checker<'_> {
    pub(super) fn store_base(arena: &Arena, mut id: ExprId) -> ExprId {
        while let Expr::Slice { base, .. } = *arena.get_expr(id).0 { id = base; }
        id
    }

    pub(super) fn store_owners(&self, arena: &Arena, id: ExprId, sum: &SafetySummaries,
        sc: &SCtx, st: &mut State, (own, escapes): (&OwnerPair, bool)) -> Option<VarId> {
        let root = self.inline_root(arena, id);
        if own.0.is_empty() && own.1.is_empty() { return self.local_root_vid(arena, root, sc); }
        let place = match *arena.get_expr(root).0 {
            Expr::Index { base, .. } if self.is_ty(base, |t| matches!(t, Ty::Slice { .. })) =>
                Self::store_base(arena, base),
            _ => root,
        };
        let dst = self.local_root_vid(arena, place, sc);
        if place != root { self.share_store((arena, sum), place, dst, sc, st, own); }
        if let Some(v) = dst { st.add_owners(v, own); }
        self.store_indirect_owners(arena, root, dst, sum, sc, st, own, self.expr_ty[id.0 as usize], escapes);
        dst
    }

    // Track isolated-storage pointer field arguments and parameter-alias copies with field precision.
    fn push_ptr_field_borrows(&self, (arena, sum, st): Inputs<'_>, id: ExprId,
        mutable: bool, sc: &SCtx, out: &mut Vec<PlaceBorrow>) {
        if matches!(arena.get_expr(id).0, Expr::Field { .. })
            || matches!(self.expr_res.get(&id), Some(ExprRes::SelfField(..) | ExprRes::WithField(..))) {
            if self.isolated_ptr_field(id, sum) { self.push_keys(arena, id, mutable, sc, st, out); }
        } else if let Some(ExprRes::Local(n)) = self.expr_res.get(&id) && let Some(v) = sc.lookup(n)
            && st.param_alias.contains(&v) && self.isolated_ptr_field(id, sum)
        {
            for &(src, k, own, ref via) in &st.pointers {
                if src == v && k >= super::safety_pointer::ADDRESS && own != v {
                    out.push((super::safety::globals::owner_key(own), sc.name_of(own).to_string(),
                        via.as_ref().map_or_else(String::new, |p| p.path.clone()), mutable.into()));
                }
            }
        }
    }

    // An indexed store also reaches earlier copies of the same incoming slice.
    pub(super) fn share_store(&self, (arena, sum): (&Arena, &SafetySummaries), base: ExprId,
        dst: Option<VarId>, sc: &SCtx, st: &mut State, own: &OwnerPair) {
        if (own.0.is_empty() && own.1.is_empty()) || !self.is_ty(base, |t| matches!(t, Ty::Slice { .. })) { return; }
        let Some(fid) = sc.auto.caller else { return };
        let owners = self.expr_owners(arena, base, sum, sc, st).0;
        let mut aliases = Vec::new();
        for (i, (_, ty, _)) in self.fns[fid.0 as usize].params.iter().enumerate() {
            if *ty != self.expr_ty[base.0 as usize] { continue; }
            let Some(&v) = sc.decl_vids.get(&(0, i as u32 + 1)) else { continue };
            let tag = SLICE_PARAM | v;
            let Some(root) = [tag, tag | ROW_TABLE].into_iter().find(|r| owners.contains(r)) else { continue };
            aliases.extend(st.borrows.iter().filter_map(|(&w, bs)|
                (Some(w) != dst && bs.contains(&root)).then_some(w)));
        }
        for w in aliases { st.add_owners(w, own); }
    }

    // A write at a scalar offset uses the same local pointer as a write at its base.
    pub(super) fn offset_local(&self, arena: &Arena, sc: &SCtx, id: ExprId, via: Option<TyId>) -> Option<VarId> {
        let Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } = *arena.get_expr(id).0 else { return None };
        let ty = via?;
        if ty == NO_TY || self.expr_ty[lhs.0 as usize] != ty
            || !self.is_ty(rhs, |t| matches!(t, Ty::Int { .. })) { return None; }
        let Ty::Ptr { inner, .. } = *self.types.get(ty) else { return None };
        if !matches!(self.types.get(inner), Ty::Int { .. } | Ty::Bool | Ty::Float { .. }) { return None; }
        let ExprRes::Local(name) = self.expr_res.get(&lhs)? else { return None };
        sc.lookup(name)
    }

    // A scalar pointer chain cannot reach the table of pointers containing it.
    pub(super) fn copied_pointer(&self, mut t: TyId) -> bool {
        if t == NO_TY || !matches!(self.types.get(t), Ty::Ptr { .. }) { return false; }
        while let Ty::Ptr { inner, .. } = self.types.get(t) { t = *inner; }
        matches!(self.types.get(t), Ty::Int { .. } | Ty::Bool | Ty::Float { .. })
    }

    pub(super) fn scalar_storage(&self, id: ExprId) -> bool { self.numeric_storage(id, false) }

    // Only iteration copies flat value records. A projection can still require cleanup.
    pub(super) fn numeric_storage(&self, id: ExprId, rows: bool) -> bool {
        let ty = self.expr_ty[id.0 as usize];
        ty != NO_TY && self.vec_buf_elem(ty).is_some_and(|(_, ptr, elem)| !ptr && self.numeric_element(elem, rows))
    }

    // An index pins pointer roots. A loop may also use a direct parameter
    // when inline_field proves it points to isolated numeric storage.
    pub(super) fn index_slot(&self, arena: &Arena, id: ExprId, sc: &SCtx, st: &State,
        iter: bool) -> Option<(VarId, usize)> {
        if !self.numeric_storage(id, iter) { return None; }
        match *self.expr_res.get(&id)? {
            ExprRes::SelfField(_, f) => Some((sc.self_vid?, f)),
            ExprRes::FieldAccess(_, f) => {
                let Expr::Field { base, .. } = *arena.get_expr(id).0 else { return None };
                let root = self.expr_res.get(&base);
                if let Some(ExprRes::Local(n)) = root && let Some(v) = sc.self_vid && sc.lookup(n) == Some(v) {
                    return Some((v, f));
                }
                if !iter || !matches!(root, Some(ExprRes::Local(_))) { self.local_root_vid(arena, id, sc)?; }
                self.inline_field(arena, id, sc, st, iter)
            }
            _ => None,
        }
    }

    pub(super) fn array_view(&self, id: ExprId, dest: TyId) -> bool {
        dest != NO_TY && self.is_ty(id, |t| matches!(t, Ty::Array { .. }))
            && self.types.is_slice_like(self.types.unwrap_opts(dest))
    }

    pub(super) fn push_arg_mutations(&self, (arena, sum, st): Inputs<'_>, sc: &SCtx, id: ExprId,
        (callee, res, pi): (ExprId, Option<&ExprRes>, usize),
        arena_arg: bool, muts: &mut Vec<PlaceBorrow>) {
        let start = muts.len();
        if !arena_arg && self.call_arg_is_mut(callee, res, pi) {
            self.push_arg_borrows(arena, id, true, sum, sc, st, muts);
            let dest = self.view_param_type(id, callee, res, pi);
            if self.borrow_view(id, dest) { self.push_keys(arena, id, true, sc, st, muts); }
        } else if self.is_escape_expr_ty(id) {
            self.push_arg_borrows(arena, id, false, sum, sc, st, muts);
        }
        let mut k = start;
        while k < muts.len() { if muts[k].3 != Access::Shared { k += 1; } else { muts.swap_remove(k); } }
    }

    // Compound assignment and increment change the local. Passing a slice by value does not.
    pub(super) fn retire_views(&self, sc: &mut SCtx, st: &mut State, target: ExprId) {
        if st.split_facts.is_empty() && sc.auto.guard_views.is_empty()
            && sc.auto.string_records.is_empty() && sc.auto.wrapper_slots.is_empty() { return; }
        if let Some(ExprRes::Local(n)) = self.expr_res.get(&target)
            && let Some(v) = sc.lookup(n) { sc.forget_views(st, v); }
    }

    pub(super) fn take_local_address(&self, sc: &mut SCtx, st: &mut State, v: VarId, ty: TyId) {
        sc.auto.pointees.remove(&v);
        sc.forget_views(st, v);
        if ty != NO_TY
            && matches!(self.types.get(ty), Ty::Slice { .. } | Ty::Bytes | Ty::Int { bits: 64, signed: false })
            && !sc.splits.addressed.contains(&v) { sc.splits.addressed.push(v); }
    }

    // An unqualified method call is recorded as Fn with no receiver expression.
    // Keep its self borrow in the same group as an explicit method receiver.
    pub(super) fn implicit_borrow(&self, res: Option<&ExprRes>, sum: &SafetySummaries,
        sc: &SCtx) -> Option<(PlaceBorrow, bool)> {
        let Some(&ExprRes::Fn(f) | &ExprRes::PushFStr { recv: None, push_fn: f, .. }) = res else { return None };
        let vid = sc.self_vid?;
        let sig = &self.fns[f.0 as usize];
        if sig.recv.is_none() && sig.recv_enum.is_none() { return None; }
        let arena_slot = !sum.closes_slot(f, 0) && !sum.arena_mutates_slot(f, 0);
        Some(((format!("#{vid}"), "self".into(), String::new(), sum.mutates_receiver(f).into()), arena_slot))
    }

    fn push_recv_borrows(&self, (arena, sum, st): Inputs<'_>, r: ExprId, rm: bool,
        sc: &SCtx, out: &mut Vec<PlaceBorrow>) {
        if self.is_ty(r, |t| matches!(t, Ty::Closure { .. })) {
            if matches!(arena.get_expr(r).0, Expr::Lambda { .. }) {
                let (mut_b, _) = self.closure_mut_owners(r, sum, sc, st);
                for o in self.expr_owners(arena, r, sum, sc, st).0 {
                    out.push((super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                        String::new(), (rm && mut_b.contains(&o)).into()));
                }
                return;
            }
            if let Some(v) = self.local_root_vid(arena, r, sc) {
                self.push_keys(arena, r, rm, sc, st, out);
                if let Some(bs) = st.borrows.get(&v) {
                    for &o in bs {
                        let m = rm && !st.inherited.contains(&(v, o));
                        out.push((super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                            String::new(), m.into()));
                    }
                }
                return;
            }
        }
        let before = out.len();
        self.push_keys(arena, r, rm, sc, st, out);
        let mut bs = FxSet::default();
        if !self.independent_receiver(arena, r, sc, st) { self.collect_ptr_borrows(arena, r, sc, st, &mut bs); }
        if out.len() == before { bs.extend(self.expr_owners(arena, r, sum, sc, st).0); }
        let shared = rm && !bs.is_empty() && self.shared_backing(arena, sum, r);
        for o in bs {
            out.push((super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                String::new(), (rm && !shared).into()));
        }
        let mut gs = FxSet::default();
        self.expr_globals(arena, r, sc, st, &mut gs);
        for g in gs { let (k, n) = self.glob_alias_entry(g); out.push((k, n, String::new(), rm.into())); }
    }

    #[allow(clippy::too_many_arguments)]
    fn alias_operand(&self, (arena, sum, st): Inputs<'_>, sc: &SCtx, (id, dest): (ExprId, TyId),
        mutable: bool, receiver: bool, arena_slot: bool, known: bool) -> Operand {
        let mut arg = Operand { loop_writer: (mutable && !sc.iter_owners.is_empty()).then_some(id), arena_slot, ..Operand::default() };
        // A write through a view record needs exclusive access to the slots,
        // while their existing string data still conflicts with another writer.
        if known && mutable && (self.writes_view_record(sum, st, id) || self.writes_view_storage(sum, st, id))
            && let Some(v) = self.local_root_vid(arena, id, sc) && let Some(owners) = st.borrows.get(&v) {
            self.push_keys(arena, id, true, sc, st, &mut arg.borrows);
            for &o in owners {
                let exclusive = o == v || !st.inherited.contains(&(v, o));
                arg.borrows.push((super::safety::globals::owner_key(o), sc.name_of(o).into(),
                    String::new(), exclusive.into()));
            }
        } else if receiver { self.push_recv_borrows((arena, sum, st), id, mutable, sc, &mut arg.borrows); }
        else {
            self.push_typed_borrows((arena, sum, st), sc, (id, dest), mutable, &mut arg.borrows);
        }
        arg.collect_mutations(self, (arena, sum, st), sc, id);
        for o in self.expr_owners(arena, id, sum, sc, st).1 {
            arg.arenas.push((super::safety::globals::owner_key(o), sc.name_of(o).to_string(), String::new()));
        }
        arg
    }

    pub(super) fn check_elements(&mut self, ctx: Inputs<'_>, sc: &mut SCtx, id: ExprId,
        elems: impl ExactSizeIterator<Item=ExprId>, span: Span) {
        if sc.in_trust || elems.len() < 2 { return; }
        let mut groups = Vec::new();
        for (i, e) in elems.enumerate() {
            if literal(ctx.0, e) { continue; }
            let mdest = match ctx.0.get_expr(id).0 {
                Expr::StructLit { fields, .. } => self.struct_field_type(id, i, &fields[i]),
                Expr::ArrayLit(_) => self.array_element_type(id),
                _ => NO_TY,
            };
            let dest = self.array_dest(e, mdest);
            groups.push(self.alias_operand(ctx, sc, (e, dest), self.element_mutable(e, mdest), false, false, false));
        }
        self.report_aliasing(id, &groups, None, (sc, ctx.2), span, false);
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn check_call_aliasing(&mut self, arena: &Arena, id: ExprId, callee: ExprId,
        args: &[CallArg], res: Option<&ExprRes>, sum: &SafetySummaries,
        sc: &mut SCtx, st: &State, span: Span) {
        if sc.in_trust { return; }
        // A receiver and a global written by the callee are separate operands.
        let call_mg = self.call_mut_globals(callee, args, res, sum);
        if args.is_empty() && call_mg == 0 { return; }
        let ctx = (arena, sum, st);
        let recv = match res {
            Some(ExprRes::MethodCall { recv, func } | ExprRes::PushFStr { recv: Some(recv), push_fn: func, .. }) =>
                Some((*recv, sum.mutates_receiver(*func),
                    !sum.closes_slot(*func, 0) && !sum.arena_mutates_slot(*func, 0)
                        && !self.in_ar_place(arena, &sum.is_ar, *recv))),
            Some(ExprRes::IfaceCall { recv, .. }) => Some((*recv, true, false)),
            _ => self.is_ty(callee, |t| matches!(t, Ty::Closure { .. })).then_some((callee, true, false)),
        };
        let implicit = self.implicit_borrow(res, sum, sc);
        let n = args.len() + usize::from(recv.is_some() || implicit.is_some()) + usize::from(call_mg != 0);
        if n < 2 || (n == 2 && args.iter().any(|a| literal(arena, a.value))) { return; }
        let mut groups = Vec::with_capacity(n);
        let known = matches!(res, Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. }))
            || matches!(res, None | Some(ExprRes::Local(_))) && self.known_fn(callee, args.len()).is_some();
        if let Some((r, rm, slot)) = recv {
            groups.push(self.alias_operand(ctx, sc, (r, NO_TY), rm, true, slot, known));
        } else if let Some((place, arena_slot)) = implicit {
            groups.push(Operand { borrows: vec![place], arena_slot, ..Operand::default() });
        }
        let order = self.call_arg_order.get(&id);
        for (ai, a) in args.iter().enumerate() {
            // Preserve positions for named argument and receiver checks.
            if literal(arena, a.value) { groups.push(Operand::default()); continue; }
            let pi = order.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let aslot = matches!(res,
                Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. })
                    if !sum.closes_slot(*f, pi + 1)
                    && !sum.arena_mutates_slot(*f, pi + 1)
                    && !self.in_ar_place(arena, &sum.is_ar, a.value));
            // A callee may close a transferred owner while reading another argument.
            let pt = self.view_param_type(a.value, callee, res, pi);
            let view = self.borrow_view(a.value, pt);
            let moved = sum.is_move_expr(&self.types, &self.expr_ty, a.value)
                && !(view && (self.is_local_expr(a.value) || self.owner_view(a.value, pt)));
            let exclusive = self.call_arg_is_mut(callee, res, pi) || moved;
            groups.push(self.alias_operand(ctx, sc, (a.value, pt), exclusive, false, aslot, known));
        }
        if call_mg != 0 { groups.push(self.global_operand(call_mg)); }
        let overlap_copy = matches!(res, Some(ExprRes::Builtin(Builtin::MemCopy))) && args.len() == 3;
        self.report_aliasing(id, &groups, Some(ctx), (sc, st), span, overlap_copy);
    }

    fn report_aliasing(&mut self, id: ExprId, groups: &[Operand], call: Option<Inputs<'_>>,
        (sc, st): (&mut SCtx, &State), span: Span, overlap_copy: bool) {
        if groups.len() < 2 || !groups.iter().any(|g| !g.mutations.is_empty()
            || g.borrows.iter().any(|b| b.3 != Access::Shared)) { return; }
        let mut chain = None;
        for (i, a) in groups.iter().enumerate() {
            if a.borrows.is_empty() && a.arenas.is_empty() && a.reads.is_empty() { continue; }
            for (j, b) in groups.iter().enumerate() {
                if i == j || (b.borrows.is_empty() && b.mutations.is_empty()) { continue; }
                let mut hit = None;
                let mut pair = None;
                // memcpy permits overlapping ranges. Mutations during argument evaluation still conflict.
                if i < j && !(overlap_copy && i == 0 && j == 1)
                    && let Some((row, peer)) = a.borrows.iter().find_map(|row|
                        b.first_conflict(&row.0, &row.2, row.3).map(|peer| (row, peer)))
                    && !call.is_some_and(|ctx| self.sibling_args(ctx, sc, id, i, j, &mut chain))
                {
                    let writer = call.and_then(|(arena, ..)| self.with_place(arena, a.loop_writer.or(b.loop_writer)?, sc));
                    hit = Some(a.stable_owner_name(b, (sc, st), row, peer, writer.map(|p| p.vid)));
                    pair = Some(AliasPair::Direct(i, j));
                }
                if hit.is_none() && !b.arena_slot {
                    hit = a.arenas.iter().find_map(|(r, name, p)|
                        b.conflicts(r, p, Access::Shared).then_some(name.as_str()));
                }
                if hit.is_none() && !a.call_global {
                    hit = b.mutations.iter().find_map(|(r, name, p, access)| {
                        let borrowed = a.conflicts(r, p, Access::Exclusive)
                            && !call.is_some_and(|ctx| self.can_reserve(ctx, sc, id, i, j));
                        if borrowed && i == 0 && *access == Access::Transfer
                            && matches!(self.expr_res.get(&id), Some(ExprRes::MethodCall { func, .. }) if self.is_owned_invoke(*func))
                        {
                            pair = Some(AliasPair::ReservedCall);
                        }
                        let overlaps = |(root, _, path): &PlaceKey|
                            super::safety::globals::root_matches(root, r) && alias_overlap(path, p);
                        if !borrowed && a.reads.iter().any(overlaps) {
                            pair = Some(AliasPair::IndexedRead(i, j));
                            return Some(name.as_str());
                        }
                        (borrowed || a.arenas.iter().any(overlaps)).then_some(name.as_str())
                    });
                }
                if let Some(dn) = hit {
                    self.emit_alias_conflict(call.map(|ctx| (ctx, pair)), groups, sc, id, span, dn);
                    return;
                }
            }
        }
    }
}
