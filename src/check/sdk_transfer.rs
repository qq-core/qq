//! Identify owned results from SDK clone and vector methods.
use super::FnSig;
use super::fx::NO_TY;
use super::safety_util::{ModMeta, std_short_name};
use crate::types::{Ty, TyId, TypeArena};

pub(super) fn std_clone_payload(types: &TypeArena, modules: ModMeta<'_>, sig: &FnSig) -> Option<TyId> {
    if sig.name != "clone" || !sig.params.is_empty() || sig.fallible || !sig.errs.is_empty() {
        return None;
    }
    let sid = sig.recv?;
    let record = &types.structs[sid.0 as usize];
    let (module, name, args) = record.generic_origin.as_ref()?;
    let [payload] = args.as_slice() else { return None };
    (*module == sig.module && record.module == sig.module && std_short_name(modules, *module) == Some("par")
        && matches!(name.as_str(), "Shared" | "SharedLock" | "OneShot")
        && *payload != NO_TY && *payload != types.error && types.get(sig.ret) == &Ty::Struct(sid)).then_some(*payload)
}

pub(super) fn std_vec_payload(types: &TypeArena, modules: ModMeta<'_>, sig: &FnSig) -> Option<TyId> {
    let sid = sig.recv?;
    let record = &types.structs[sid.0 as usize];
    let (module, name, args) = record.generic_origin.as_ref()?;
    let [elem] = args.as_slice() else { return None };
    if *module != sig.module || record.module != sig.module || std_short_name(modules, *module) != Some("vec")
        || *elem == NO_TY || *elem == types.error || sig.ret == NO_TY || sig.ret == types.error {
        return None;
    }
    let exact = match (name.as_str(), sig.name.as_str(), sig.params.as_slice()) {
        ("Vec", "pop", []) | ("VecIntoIter", "next", []) => types.get(sig.ret) == &Ty::Opt(*elem),
        ("Vec", "swap_remove" | "_take_slot", [(_, ty, _)]) => *ty == types.u64_ && sig.ret == *elem,
        ("Vec", "take", []) => types.get(sig.ret) == &Ty::Struct(sid),
        ("Vec", "into_iter", []) => {
            let Ty::Struct(it) = *types.get(sig.ret) else { return None };
            let result = &types.structs[it.0 as usize];
            result.module == *module && result.generic_origin.as_ref()
                .is_some_and(|(m, n, a)| m == module && n == "VecIntoIter" && a == args)
        }
        _ => false,
    };
    exact.then_some(*elem)
}
