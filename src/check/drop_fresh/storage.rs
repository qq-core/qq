//! Check the complete call graph of a temporary storage producer.
use super::*;
use crate::check::{effects::EdgeKind, safety_util};

impl Checker<'_> {
    fn storage_effects_known(&self, f: FnId, helper: bool, trusted_call: bool) -> bool {
        let sig = &self.fns[f.0 as usize];
        if sig.has_arena_trust || self.fn_calls_extern.contains(&f) || self.fn_has_ind_call.contains(&f)
        {
            return false;
        }
        let effects = sig.declared_effects.0 | sig.inferred_effects.0;
        let mem = effects & Effects::MEM.0 != 0;
        if !sig.has_trust && !mem { return true; }
        helper && self.modules[sig.module].is_std && effects & Effects::STATE.0 == 0 && (!mem || trusted_call)
    }

    pub(super) fn storage_append(&self, sid: StructId, fid: FnId) -> bool {
        let f = &self.fns[fid.0 as usize];
        f.module == self.types.structs[sid.0 as usize].module && f.recv == Some(sid) && f.ret == self.types.void
            && matches!(f.name.split('$').next(), Some("push" | "push_byte" | "push_u64"))
    }

    // A helper may forward a view. It cannot establish ownership of the result.
    fn storage_helper(&self, f: FnId, sum: &impl FreshOwnerFacts, seen: &mut Vec<FnId>, trusted_call: bool) -> bool {
        // Check the incoming edge even when we have visited the body in a trusted context.
        if !self.storage_effects_known(f, true, trusted_call) { return false; }
        if seen.contains(&f) { return true; }
        if seen.len() >= 256 { return false; }
        let i = f.0 as usize;
        let sig = &self.fns[i];
        let sdk = self.modules[sig.module].is_std;
        // A trusted writer may fill one owner from scalar values or strings.
        // Reject exchanges with a second handle or a returned owner.
        if sig.has_trust {
            let mut writes_owner = false;
            let mut handles = 0;
            for &(_, ty, _) in &sig.params {
                if ty == NO_TY { return false; }
                if ty == self.types.str_ || self.independent_scalar(ty) { continue; }
                handles += 1;
                if let Ty::Ptr { is_const: false, inner } = *self.types.get(ty) {
                    writes_owner |= sum.is_owning_ty(&self.types, inner);
                }
            }
            if writes_owner && (handles != 1 || sig.recv.is_some() || sig.recv_enum.is_some()
                || (sig.ret != self.types.void && !self.independent_scalar(sig.ret)))
            {
                return false;
            }
        }
        let Some(flow) = sum.return_flow(f) else { return false };
        if flow != 0 {
            let ret = self.unwrap_opt(sig.ret);
            if ret == NO_TY || (ret != self.types.str_
                && !(sdk && matches!(*self.types.get(ret), Ty::Ptr { .. } | Ty::Slice { .. })))
            {
                return false;
            }
        }
        seen.push(f);
        self.eff_callees[i].iter().all(|&(ci, trusted, kind)| {
            let internal = sdk && trusted && kind == EdgeKind::Call;
            self.storage_helper(FnId(ci as u32), sum, seen, internal)
        })
    }

    // A cycle may preserve a fresh result, but cannot establish one.
    // Return 0 for an unproven result, 1 for a cycle and 2 for fresh storage.
    pub(super) fn fresh_storage_fn(&self, f: FnId, sum: &impl FreshOwnerFacts, seen: &mut Vec<FnId>) -> u8 {
        let fi = f.0 as usize;
        let sig = &self.fns[fi];
        let ret_ty = self.unwrap_opt(sig.ret);
        if ret_ty == NO_TY { return 0; }
        let Some((sid, false, _)) = self.vec_buf_elem(ret_ty) else { return 0 };
        if self.buf_result(f, sid, None) || self.storage_constructor(sid, f) { return 2; }
        if seen.contains(&f) { return 1; }
        if seen.len() >= 16 || !self.storage_effects_known(f, false, false) { return 0; }
        let Some(ret_flow) = sum.return_flow(f) else { return 0 };
        if (sig.recv.is_some() || sig.recv_enum.is_some()) && ret_flow & 1 != 0 { return 0; }
        let is_thunk = self.fn_captures.get(&f).is_some_and(|caps| {
            caps.iter().all(|&(_, ct, _)| {
                ct != NO_TY && !sum.is_owning_ty(&self.types, ct)
                    && !safety_util::contains_callable(&self.types, ct, &mut Vec::new())
                    && !self.contains_ptr_sdk(ct, &mut Vec::new())
            })
        });
        if self.fn_captures.contains_key(&f) && !is_thunk { return 0; }
        for (pi, (pname, pt, _)) in sig.params.iter().enumerate() {
            if pi == 0 && is_thunk && pname == "__env" { continue; }
            if *pt == NO_TY || safety_util::contains_callable(&self.types, *pt, &mut Vec::new()) {
                return 0;
            }
            if (pi >= 63 || ret_flow & (1u64 << (pi + 1)) != 0)
                && self.contains_ptr_sdk(*pt, &mut Vec::new())
            {
                return 0;
            }
        }
        seen.push(f);
        let mut helpers = Vec::new();
        let mut found = false;
        for &(ci, _, kind) in &self.eff_callees[fi] {
            let cf = FnId(ci as u32);
            // Generic cleanup and callback edges must be safe, but cannot prove a return.
            if kind != EdgeKind::TypeDependent && self.unwrap_opt(self.fns[ci].ret) == ret_ty {
                match self.fresh_storage_fn(cf, sum, seen) {
                    0 => { seen.pop(); return 0; }
                    2 => found = true,
                    _ => {}
                }
            } else if !self.storage_helper(cf, sum, &mut helpers, false) {
                seen.pop();
                return 0;
            }
        }
        seen.pop();
        if found { 2 } else { 0 }
    }
}
