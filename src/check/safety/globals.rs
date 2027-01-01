//! Mutable global borrow tracking and interprocedural global-mutation summaries.

mod walk;

use super::super::collect::Checker;
use super::super::fx::*;
use super::super::safety_alias::{Access, Operand};
use super::super::{safety_borrow::PlaceBorrow, safety_state::*};
use super::super::safety_sum::SafetySummaries;
use super::super::safety_util::{contains_mut_ptr, is_escape_ty, peel_casts};
use super::super::*;

// Distinct from SLICE_PARAM (bit 31), ROW_TABLE (bit 30), and RET_SENTINEL (u32::MAX).
pub(in super::super) const GLOBAL_OWNER: VarId = 1 << 29;
pub(in super::super) const GLOBAL_ANY: VarId = GLOBAL_OWNER | ((1 << 29) - 1);
pub(in super::super) const GLOB_ANY_BIT: u64 = 1u64 << 63;

#[inline]
pub(in super::super) fn global_owner(gid: u32) -> VarId {
    if gid < 63 { GLOBAL_OWNER | gid } else { GLOBAL_ANY }
}
#[inline]
pub(in super::super) fn is_global_owner(v: VarId) -> bool {
    (v >> 29) == 1
}
#[inline]
pub(in super::super) fn global_bit(gid: u32) -> u64 {
    if gid < 63 { 1u64 << gid } else { GLOB_ANY_BIT }
}

pub(in super::super) fn owner_key(v: VarId) -> String {
    if is_global_owner(v) {
        if v == GLOBAL_ANY { "@g*".into() } else { format!("@g{}", v & !GLOBAL_OWNER) }
    } else { format!("#{v}") }
}

#[inline]
pub(in super::super) fn root_matches(a: &str, b: &str) -> bool {
    a == b || (a == "@g*" && b.starts_with("@g")) || (b == "@g*" && a.starts_with("@g"))
}

pub(in super::super) fn push_global_owners(mut mask: u64, out: &mut FxSet<VarId>) {
    if mask & GLOB_ANY_BIT != 0 { out.insert(GLOBAL_ANY); mask &= !GLOB_ANY_BIT; }
    while mask != 0 { out.insert(global_owner(mask.trailing_zeros())); mask &= mask - 1; }
}

#[derive(Default)]
pub(in super::super) struct GlobalSummaries {
    pub fn_mut: Vec<u64>,
    pub fn_ret: Vec<u64>,
    pub fn_out: Vec<(u64, u64)>,
    pub iface_mut: FxMap<(IfaceId, usize), u64>,
    pub iface_ret: FxMap<(IfaceId, usize), u64>,
    pub fnptr_mut: FxMap<TyId, u64>,
    pub fnptr_ret: FxMap<TyId, u64>,
}

impl GlobalSummaries {
    #[inline]
    pub(in super::super) fn fn_mut_mask(&self, f: FnId) -> u64 {
        self.fn_mut.get(f.0 as usize).copied().unwrap_or(0)
    }
    #[inline]
    pub(in super::super) fn fn_ret_mask(&self, f: FnId) -> u64 {
        self.fn_ret.get(f.0 as usize).copied().unwrap_or(0)
    }
    #[inline]
    pub(in super::super) fn fn_out_mask(&self, f: FnId) -> (u64, u64) {
        self.fn_out.get(f.0 as usize).copied().unwrap_or((0, 0))
    }
    #[inline]
    pub(in super::super) fn iface_mut_mask(&self, i: IfaceId, m: usize) -> u64 {
        self.iface_mut.get(&(i, m)).copied().unwrap_or(0)
    }
    #[inline]
    pub(in super::super) fn iface_ret_mask(&self, i: IfaceId, m: usize) -> u64 {
        self.iface_ret.get(&(i, m)).copied().unwrap_or(0)
    }
    #[inline]
    pub(in super::super) fn fnptr_ret_mask(&self, t: TyId) -> u64 {
        self.fnptr_ret.get(&t).copied().unwrap_or(0)
    }
}

impl Checker<'_> {
    fn refresh_indirect_globals(&self, gs: &mut GlobalSummaries, taken: &[FnId], closures: &[FnId]) {
        gs.iface_mut.clear();
        gs.iface_ret.clear();
        let mut icnt = FxMap::<IfaceId, usize>::default();
        let mut add_if = |iid: IfaceId, fns: &[FnId]| {
            *icnt.entry(iid).or_default() += 1;
            for (mi, &f) in fns.iter().enumerate() {
                *gs.iface_mut.entry((iid, mi)).or_default() |= gs.fn_mut[f.0 as usize];
                *gs.iface_ret.entry((iid, mi)).or_default() |= gs.fn_ret[f.0 as usize];
            }
        };
        for (iid, _, fns) in &self.vtables { add_if(*iid, fns); }
        for i in 0..self.types.ifaces.len() {
            let iid = IfaceId(i as u32);
            for s in 0..self.types.structs.len() {
                let sid = StructId(s as u32);
                if !self.vtable_map.contains_key(&(iid, sid))
                    && let Some(fns) = self.struct_impls_iface(sid, iid)
                {
                    add_if(iid, &fns);
                }
            }
        }
        drop(add_if);
        for (i, ii) in self.types.ifaces.iter().enumerate() {
            let iid = IfaceId(i as u32);
            if icnt.get(&iid).copied().unwrap_or(0) == 0 {
                for (mi, m) in ii.methods.iter().enumerate() {
                    if m.effects.0 & (Effects::STATE.0 | Effects::MEM.0) != 0 {
                        gs.iface_mut.insert((iid, mi), GLOB_ANY_BIT);
                        if is_escape_ty(&self.types, m.ret, &mut Vec::new()) {
                            gs.iface_ret.insert((iid, mi), GLOB_ANY_BIT);
                        }
                    }
                }
            }
        }
        gs.fnptr_mut.clear();
        gs.fnptr_ret.clear();
        for (ti, t) in self.types.tys.iter().enumerate() {
            let (Ty::FnPtr { params, ret, .. } | Ty::Closure { params, ret, .. }) = t else { continue };
            let (ty, mut mm, mut rm, mut any) = (TyId(ti as u32), 0u64, 0u64, false);
            for (shift, fns) in [(0, taken), (1, closures)] {
                if shift == 1 && !matches!(t, Ty::Closure { .. }) { continue; }
                for &fid in fns {
                    let s = &self.fns[fid.0 as usize];
                    if !s.fits_callback_errors(t)
                        || s.recv.is_some()
                        || s.ret != *ret
                        || s.params.len() != params.len() + shift
                    {
                        continue;
                    }
                    if !s.params[shift..].iter().zip(params).all(|((_, pt, _), p)| match t {
                        Ty::FnPtr { .. } => self.types.fn_param_accepts(*pt, *p),
                        _ => pt == p,
                    }) {
                        continue;
                    }
                    // A named function must satisfy the closure's effect bound at conversion.
                    if shift == 0 && let Ty::Closure { effects, .. } = t
                        && s.effective_effects().union(self.closure_bounds.ceiling(fid)).diff(*effects).0 & Effects::ENFORCED.0 != 0
                    { continue; }
                    mm |= gs.fn_mut[fid.0 as usize];
                    rm |= gs.fn_ret[fid.0 as usize];
                    any = true;
                }
            }
            let effects = match t {
                Ty::Closure { effects, .. } => *effects,
                _ => self.erased.private_targets.get(&ty).copied().unwrap_or(Effects::ALL),
            };
            if !any && effects.0 & (Effects::STATE.0 | Effects::MEM.0) != 0 {
                mm = GLOB_ANY_BIT;
                if is_escape_ty(&self.types, *ret, &mut Vec::new()) { rm = GLOB_ANY_BIT; }
            }
            if mm != 0 { gs.fnptr_mut.insert(ty, mm); }
            if rm != 0 { gs.fnptr_ret.insert(ty, rm); }
        }
    }

    pub(in super::super) fn global_root(&self, arena: &Arena, mut id: ExprId) -> Option<u32> {
        for _ in 0..32 {
            if let Some(ExprRes::Global(gid)) = self.expr_res.get(&id) { return Some(gid.0); }
            match *arena.get_expr(id).0 {
                Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Slice { base, .. }
                | Expr::Deref(base)
                | Expr::AddrOf(base)
                | Expr::Try(base)
                | Expr::Cast { inner: base, .. } => id = base,
                _ => return None,
            }
        }
        None
    }

    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn invalidate_globals(
        &mut self,
        sc: &mut SCtx,
        st: &mut State,
        mask: u64,
        skip: Option<VarId>,
        key: u32,
        span: Span,
    ) {
        if mask == 0 { return; }
        let mut owners = Vec::new();
        if mask & GLOB_ANY_BIT != 0 {
            for bs in st.borrows.values().chain(st.arena_borrows.values()) {
                for &o in bs { if is_global_owner(o) && !owners.contains(&o) { owners.push(o); } }
            }
            for &(o, _) in &sc.index_roots { if is_global_owner(o) && !owners.contains(&o) { owners.push(o); } }
            for &((o, _), _, _) in &sc.iter_owners { if is_global_owner(o) && !owners.contains(&o) { owners.push(o); } }
            if !owners.contains(&GLOBAL_ANY) { owners.push(GLOBAL_ANY); }
        } else {
            let mut m = mask;
            while m != 0 { owners.push(global_owner(m.trailing_zeros())); m &= m - 1; }
            owners.push(GLOBAL_ANY);
        }
        for o in owners {
            self.invalidate_owner(sc, st, o, skip, key, span);
            self.invalidate_arena_owner(st, o, skip, Some(span));
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn apply_out_globals(
        &mut self,
        arena: &Arena,
        func: FnId,
        recv: Option<ExprId>,
        args: &[CallArg],
        ord: Option<&[usize]>,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        let (dm, gm) = sum.globals.fn_out_mask(func);
        if gm == 0 || dm == 0 { return; }
        let mut own = OwnerPair::default();
        push_global_owners(gm, &mut own.0);
        if let Some(rv) = recv
            && dm & 1 != 0
            && let Some(v) = self.store_owners(arena, rv, sum, sc, st, &own)
        {
            self.sync_glob_alias(v, st);
        }
        for (ai, a) in args.iter().enumerate() {
            let pi = ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            if pi < 63 && dm & (1u64 << (pi + 1)) != 0 {
                let pl = match *arena.get_expr(peel_casts(arena, a.value)).0 {
                    Expr::AddrOf(p) => p,
                    _ => a.value,
                };
                if let Some(v) = self.store_owners(arena, pl, sum, sc, st, &own) { self.sync_glob_alias(v, st); }
            }
        }
    }

    pub(in super::super) fn sync_glob_alias(&self, vid: VarId, st: &mut State) {
        if let Some(bs) = st.borrows.get(&vid) {
            let gs: Vec<u32> = bs
                .iter()
                .copied()
                .filter(|&o| is_global_owner(o))
                .map(|o| if o == GLOBAL_ANY { u32::MAX } else { o & !GLOBAL_OWNER })
                .collect();
            if !gs.is_empty() { st.glob_alias.entry(vid).or_default().extend(gs); }
        }
    }

    pub(in super::super) fn glob_alias_entry(&self, g: u32) -> (String, String) {
        self.globals
            .get(g as usize)
            .map_or_else(|| ("@g*".into(), "global state".into()), |gi| (format!("@g{g}"), gi.name.clone()))
    }

    fn global_call_target(&self, res: Option<&ExprRes>, callee: ExprId, argc: usize) -> Option<ExprRes> {
        if matches!(res, None | Some(ExprRes::Local(_))) { self.known_fn(callee, argc).map(ExprRes::Fn) } else { None }
    }

    // Helpers can appear after we compute global summaries. Their user closes still have summaries.
    pub(in super::super) fn close_globals_mask(&self, sum: &SafetySummaries, root: FnId) -> u64 {
        let mut mask = 0;
        for (id, helper) in self.close_calls(root) {
            if !helper { mask |= sum.globals.fn_mut_mask(id); }
        }
        mask
    }

    pub(in super::super) fn call_mut_globals(
        &self,
        callee: ExprId,
        args: &[CallArg],
        res: Option<&ExprRes>,
        sum: &SafetySummaries,
    ) -> u64 {
        if self.globals.is_empty() { return 0; }
        let known = self.global_call_target(res, callee, args.len());
        match known.as_ref().or(res) {
            Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. } | ExprRes::PushFStr { push_fn: f, .. }) => {
                sum.globals.fn_mut_mask(*f)
            }
            Some(ExprRes::IfaceCall { iface, method, .. }) => sum.globals.iface_mut_mask(*iface, *method),
            Some(ExprRes::ExternFn(eid)) => {
                if self.externs[eid.0 as usize].effects.0 & Effects::STATE.0 != 0 {
                    GLOB_ANY_BIT
                } else {
                    0
                }
            }
            Some(ExprRes::Builtin(Builtin::DropVal(Some(cf)))) => self.close_globals_mask(sum, *cf),
            _ => {
                let ct = self.expr_ty[callee.0 as usize];
                if ct != NO_TY && matches!(self.types.get(ct), Ty::FnPtr { .. } | Ty::Closure { .. }) {
                    sum.globals.fnptr_mut_mask(self, callee, ct)
                } else {
                    0
                }
            }
        }
    }

    pub(in super::super) fn push_global_muts(&self, mut mask: u64, out: &mut Vec<PlaceBorrow>) {
        if mask & GLOB_ANY_BIT != 0 {
            out.push(("@g*".into(), "global state".into(), String::new(), Access::Exclusive));
            mask &= !GLOB_ANY_BIT;
        }
        while mask != 0 {
            let gid = mask.trailing_zeros() as usize;
            let name = self.globals.get(gid).map_or_else(|| "global state".into(), |g| g.name.clone());
            out.push((format!("@g{gid}"), name, String::new(), Access::Exclusive));
            mask &= mask - 1;
        }
    }

    pub(in super::super) fn global_operand(&self, mask: u64) -> Operand {
        let mut op = Operand::default();
        op.call_global = true;
        self.push_global_muts(mask, &mut op.borrows);
        op
    }

    pub(in super::super) fn check_global_view_escape(
        &mut self,
        own: &OwnerPair,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
    ) {
        if sc.in_trust || sc.fn_has_mem || self.globals.is_empty() { return; }
        let bad = own.0.iter().chain(&own.1).copied().any(|v| {
            is_global_owner(v)
                && (v == GLOBAL_ANY
                    || self
                        .globals
                        .get((v & !GLOBAL_OWNER) as usize)
                        .is_some_and(|g| sum.is_owning_ty(&self.types, g.ty)))
        });
        if bad {
            self.emit_e122(
                sc,
                span,
                "cannot store a view of mutable owning global into a global variable (may dangle on mutation)".into(),
            );
        }
    }
}
