//! Arena struct/place helpers and `SafetySummaries` definition.
mod direct;
mod dispatch;

use super::collect::Checker;
use super::fx::{FxMap, NO_TY};
use super::layout::value_node;
use super::safety_state::{OwnerPair, SCtx, State};
use super::safety_sum::FlowCtx;
use super::safety_util::{ModMeta, chan_elem_ty, contains_mut_ptr, peel_casts};
use super::*;

pub(super) type StoreMat = [u64; 64];

// Slot 0 is the receiver. A closure thunk has one extra parameter for its environment.
pub(super) fn merge_stores(rows: &mut Vec<u64>, source: &[u64], shift: usize) {
    let n = source.len().saturating_sub(shift);
    if n > rows.len() {
        rows.resize(n, 0);
    }
    for (dst, &src) in rows.iter_mut().zip(source.iter().skip(shift)) {
        *dst |= src >> shift;
    }
}

#[derive(Default)]
pub(super) struct IfaceSummary {
    pub closes: u64,
    pub global: u64,
    pub stores: Vec<u64>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum ReceiverWrite {
    None,
    Scalar,
    Other,
}

pub(super) struct SafetySummaries {
    pub owning: Vec<bool>,
    pub non_copy: Vec<bool>,
    pub is_ar: Vec<bool>,
    pub has_ar: Vec<bool>,
    pub receiver_write: Vec<ReceiverWrite>,
    pub fn_self_export: Vec<bool>,
    pub fn_callback_args: Vec<Box<[u64]>>,
    pub fn_ret_borrows: Vec<u64>,
    pub fn_ret_arena: Vec<u64>,
    pub fn_stores_arg: Vec<Box<[u64]>>,
    pub fn_stores_arena: Vec<Box<[u64]>>,
    pub fn_stores_global: Vec<u64>,
    pub fn_closes_arg: Vec<u64>,
    pub fn_closes_ptr: Vec<u64>,
    pub indirect_close: bool,
    pub fn_must_close_arg: Vec<u64>,
    pub fn_mutates_param: Vec<u64>,
    pub fn_arena_mut: Vec<u64>,
    pub fn_backing_mut: Vec<u64>,
    pub iface_summary: FxMap<(IfaceId, usize), IfaceSummary>,
    pub fnptr_stores: FxMap<TyId, Vec<u64>>,
    pub fnptr_glob: FxMap<TyId, u64>,
    pub closure_cap_flows: FxMap<FnId, super::safety::closure_flow::ClosureCapFlow>,
    pub globals: super::safety::globals::GlobalSummaries,
    pub self_stores: super::safety::self_store::SelfStoreSummaries,
    pub intra: super::safety::intra::IntraSummaries,
}

impl SafetySummaries {
    pub(super) fn mutates_receiver(&self, fid: FnId) -> bool {
        self.receiver_write[fid.0 as usize] != ReceiverWrite::None
    }
    pub(super) fn scalar_receiver(&self, fid: FnId) -> bool {
        self.receiver_write[fid.0 as usize] == ReceiverWrite::Scalar
    }
    #[inline]
    pub(super) fn must_close_slot(&self, fid: FnId, slot: usize) -> bool {
        slot < 64 && self.fn_must_close_arg[fid.0 as usize] & (1u64 << slot) != 0
    }
    #[inline]
    pub(super) fn stores_into(&self, fid: FnId, dst: usize, src: usize) -> bool {
        dst >= 64
            || src >= 64
            || self.fn_stores_arg[fid.0 as usize].get(dst).is_some_and(|row| row & (1u64 << src) != 0)
    }
    pub(super) fn stored_owners<'a>(
        &self,
        fid: FnId,
        dst: usize,
        src: usize,
        own: &'a OwnerPair,
    ) -> std::borrow::Cow<'a, OwnerPair> {
        if src >= 64 || !self.fn_stores_arena[fid.0 as usize].get(dst).is_some_and(|r| r & (1u64 << src) != 0) {
            return std::borrow::Cow::Borrowed(own);
        }
        let mut a = own.1.clone();
        a.extend(own.0.iter().copied());
        std::borrow::Cow::Owned((Default::default(), a))
    }
    #[inline]
    pub(super) fn stores_to_global(&self, fid: FnId, slot: usize) -> bool {
        slot >= 64 || (self.fn_stores_global[fid.0 as usize] & (1u64 << slot)) != 0
    }
    #[inline]
    pub(super) fn closes_slot(&self, fid: FnId, slot: usize) -> bool {
        slot >= 64 || (self.fn_closes_arg[fid.0 as usize] & (1u64 << slot)) != 0
    }
    #[inline]
    pub(super) fn mutates_slot(&self, fid: FnId, slot: usize) -> bool {
        slot >= 64 || (self.fn_mutates_param[fid.0 as usize] & (1u64 << slot)) != 0
    }
    #[inline]
    pub(super) fn arena_mutates_slot(&self, fid: FnId, slot: usize) -> bool {
        slot >= 64 || (self.fn_arena_mut[fid.0 as usize] & (1u64 << slot)) != 0
    }

    pub(super) fn is_owning_ty(&self, types: &TypeArena, ty: TyId) -> bool {
        value_node(types, ty, false).is_some_and(|i| self.owning[i])
    }

    #[inline]
    pub(super) fn is_owning_expr(&self, types: &TypeArena, expr_ty: &[TyId], id: ExprId) -> bool {
        expr_ty[id.0 as usize] != NO_TY && self.is_owning_ty(types, expr_ty[id.0 as usize])
    }
}

fn ty_has_ar(types: &TypeArena, has_ar: &[bool], ty: TyId) -> bool {
    value_node(types, ty, false).is_some_and(|i| has_ar[i])
}

impl Checker<'_> {
    pub(super) fn propagate_type_flags(&self, owning: &mut [bool]) -> (Vec<bool>, Vec<bool>, Vec<bool>) {
        let mut non_copy = owning.to_vec();
        for (i, nc) in non_copy.iter_mut().enumerate().take(self.types.structs.len()) {
            if super::safety::thread::is_interior_mut_struct(&self.types, self.mod_meta(), StructId(i as u32)) {
                *nc = true;
            }
        }
        let mut is_ar = vec![false; self.types.structs.len()];
        let mut has_ar = vec![false; owning.len()];
        for f in &self.fns {
            if let Some(sid) = f.recv
                && f.has_arena_trust
                && (sid.0 as usize) < is_ar.len()
            {
                is_ar[sid.0 as usize] = true;
                has_ar[sid.0 as usize] = true;
            }
        }
        // Seed direct facts once. A node can gain each property at most once.
        let mut todo: Vec<_> = (0..owning.len()).filter(|&i| owning[i] || non_copy[i] || has_ar[i]).collect();
        if !todo.is_empty() {
            let uses = self.value_edges(true);
            while let Some(i) = todo.pop() {
                for &j in &uses[i] {
                    let keep_own = owning[i]
                        && !owning[j]
                        && !super::safety::thread::is_uninit_struct(&self.types, self.mod_meta(), StructId(j as u32));
                    if keep_own || (non_copy[i] && !non_copy[j]) || (has_ar[i] && !has_ar[j]) {
                        owning[j] |= keep_own;
                        non_copy[j] |= non_copy[i];
                        has_ar[j] |= has_ar[i];
                        todo.push(j);
                    }
                }
            }
        }
        (non_copy, is_ar, has_ar)
    }

    pub(super) fn in_ar_place(&self, arena: &Arena, is_ar: &[bool], mut id: ExprId) -> bool {
        for _ in 0..32 {
            if let Some(ExprRes::SelfField(sid, _) | ExprRes::WithField(_, sid, _)) = self.expr_res.get(&id) {
                return is_ar.get(sid.0 as usize).copied().unwrap_or(false);
            }
            match arena.get_expr(id).0 {
                Expr::Field { base, .. } | Expr::Index { base, .. } => {
                    let bt = self.expr_ty[base.0 as usize];
                    if bt != NO_TY
                        && let Some((sid, _)) = self.types.struct_id_of(bt)
                        && is_ar.get(sid.0 as usize).copied().unwrap_or(false)
                    {
                        return true;
                    }
                    id = *base;
                }
                Expr::AddrOf(b) | Expr::Deref(b) | Expr::Try(b) | Expr::Cast { inner: b, .. } => id = *b,
                _ => return false,
            }
        }
        false
    }

    #[inline]
    pub(super) fn ty_has_ar_expr(&self, has_ar: &[bool], id: ExprId) -> bool {
        let t = self.expr_ty[id.0 as usize];
        t != NO_TY && ty_has_ar(&self.types, has_ar, t)
    }

    pub(super) fn is_ar_bi(&self, arena: &Arena, is_ar: &[bool], has_ar: &[bool], id: ExprId) -> bool {
        if self.in_ar_place(arena, is_ar, id) {
            return true;
        }
        let t = self.expr_ty[peel_casts(arena, id).0 as usize];
        if t == NO_TY {
            return false;
        }
        ty_has_ar(&self.types, has_ar, t)
            || matches!(*self.types.get(t), Ty::Ptr { inner, .. } if ty_has_ar(&self.types, has_ar, inner))
    }

    /// A local value without external mutable pointers cannot write through a caller argument.
    pub(super) fn dst_slot_mask(&self, arena: &Arena, mut id: ExprId, full: u64) -> u64 {
        if full == 0 {
            return 0;
        }
        let (mut seen, mut leaf_ty, mut projected) = (Vec::new(), NO_TY, false);
        loop {
            match arena.get_expr(id).0 {
                Expr::AddrOf(i) | Expr::Try(i) => id = *i,
                Expr::Cast { inner, .. } => {
                    let t = self.expr_ty[id.0 as usize];
                    seen.clear();
                    if t != NO_TY && has_ext_mut_ptr(&self.types, self.mod_meta(), t, &mut seen) {
                        return full;
                    }
                    if !projected {
                        leaf_ty = NO_TY;
                    }
                    id = *inner;
                }
                Expr::Field { base, .. } | Expr::Index { base, .. }
                    if self.is_ty(*base, |t| matches!(t, Ty::Struct(_) | Ty::Array { .. })) =>
                {
                    if !projected {
                        leaf_ty = self.expr_ty[id.0 as usize];
                        projected = true;
                    }
                    id = *base;
                }
                Expr::Ident(_) if self.is_local_expr(id) => {
                    let t = if projected { leaf_ty } else { self.expr_ty[id.0 as usize] };
                    seen.clear();
                    return if t != NO_TY && !has_ext_mut_ptr(&self.types, self.mod_meta(), t, &mut seen) {
                        0
                    } else {
                        full
                    };
                }
                _ => return full,
            }
        }
    }

    /// Revive a closed (not freed/moved/raii/deferred/invalidated) pointer target overwritten via `*e = val`.
    pub(super) fn revive_closed_deref(&self, arena: &Arena, inner: ExprId, sc: &SCtx, st: &mut State) -> bool {
        let Expr::Ident(n) = arena.get_expr(inner).0 else { return false };
        if !self.is_local_expr(inner) {
            return false;
        }
        let Some(v) = sc.lookup(n) else { return false };
        if st.freed.contains(&v)
            || st.raii.contains(&v)
            || st.deferred.contains(&v)
            || st.moved.contains(&v)
            || st.invalidated.contains_key(&v)
        {
            return false;
        }
        let solo = st.borrows.get(&v).filter(|bs| bs.len() == 1).map(|bs| *bs.iter().next().unwrap());
        if solo.is_some_and(|o| st.freed.contains(&o) || st.moved.contains(&o)) {
            return false;
        }
        if !st.is_path_closed(v, "") && !solo.is_some_and(|o| st.is_path_closed(o, "")) {
            return false;
        }
        st.revive_path(v, "");
        if let Some(o) = solo
            && !st.raii.contains(&o)
            && !st.deferred.contains(&o)
        {
            st.revive_path(o, "");
        }
        true
    }

    /// Revive a closed (not freed/moved/raii/deferred) pointer destination overwritten by `trust { memcpy(dst, ...) }`.
    pub(super) fn revive_trust_dst(&self, arena: &Arena, arg: ExprId, sc: &SCtx, st: &mut State) {
        let _ = self.revive_closed_deref(arena, peel_casts(arena, arg), sc, st);
    }
}

pub(super) fn ty_has_mut_owning_ptr(types: &TypeArena, sum: &SafetySummaries, ty: TyId, seen: &mut Vec<TyId>) -> bool {
    if ty == NO_TY || seen.contains(&ty) {
        return false;
    }
    seen.push(ty);
    match *types.get(ty) {
        Ty::Ptr { is_const: false, inner } => {
            sum.is_owning_ty(types, inner) || ty_has_mut_owning_ptr(types, sum, inner, seen)
        }
        Ty::Slice { inner: i, .. } | Ty::Opt(i) | Ty::Array { inner: i, .. } => {
            ty_has_mut_owning_ptr(types, sum, i, seen)
        }
        Ty::Struct(s) => {
            types.structs[s.0 as usize].fields.iter().any(|f| ty_has_mut_owning_ptr(types, sum, f.ty, seen))
        }
        Ty::Enum(e) => types.enums[e.0 as usize]
            .variants
            .iter()
            .any(|v| v.fields.iter().any(|(_, ft, _)| ty_has_mut_owning_ptr(types, sum, *ft, seen))),
        _ => false,
    }
}

/// Check for external mutable handles, excluding backing storage owned by standard containers.
pub(super) fn has_ext_mut_ptr(types: &TypeArena, m: ModMeta<'_>, ty: TyId, seen: &mut Vec<TyId>) -> bool {
    if ty == NO_TY || seen.contains(&ty) {
        return false;
    }
    seen.push(ty);
    match *types.get(ty) {
        Ty::Ptr { is_const: false, .. }
        | Ty::Iface(_)
        | Ty::Slice { is_const: false, .. }
        | Ty::Bytes
        | Ty::Closure { .. } => true,
        Ty::Ptr { is_const: true, inner } | Ty::Slice { is_const: true, inner } => {
            super::safety::thread::has_interior_mut(types, m, inner, &mut Vec::new())
        }
        Ty::Opt(i) | Ty::Array { inner: i, .. } => has_ext_mut_ptr(types, m, i, seen),
        Ty::Struct(s) => {
            if let Some((_, _, et)) = vec_buf_elem_with(types, ty, |i| &m[i].name, |i| m[i].is_std) {
                return has_ext_mut_ptr(types, m, et, seen);
            }
            if let Some(et) = chan_elem_ty(types, m, ty) {
                return has_ext_mut_ptr(types, m, et, seen);
            }
            let si = &types.structs[s.0 as usize];
            super::safety_alias::std_container_ext_mut_ptr(types, m, si, seen)
                .unwrap_or_else(|| si.fields.iter().any(|f| has_ext_mut_ptr(types, m, f.ty, seen)))
        }
        Ty::Enum(e) => types.enums[e.0 as usize]
            .variants
            .iter()
            .any(|v| v.fields.iter().any(|(_, ft, _)| has_ext_mut_ptr(types, m, *ft, seen))),
        _ => false,
    }
}
