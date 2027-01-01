//! Payloads carried by a transferred collection value.
use super::FnSig;
use super::fx::NO_TY;
use super::safety_util::{ModMeta, std_short_name};
use crate::types::{Ty, TyId, TypeArena};

pub(super) fn table_cursor(si: &crate::types::StructInfo, module: Option<&str>, method: &str) -> bool {
    let name = si.generic_origin.as_ref().map(|o| o.1.as_str());
    match module {
        Some("map") if method == "get" => name == Some("Map"),
        Some("map") => matches!(method, "clone" | "entries" | "into_entries" | "into_iter")
            && (si.name == "StrMap" || name == Some("Map")),
        Some("owned_map") => matches!(method, "clone" | "into_entries" | "into_iter") && name == Some("OwnedStrMap"),
        _ => false,
    }
}

// A table copy owns its slots. Borrowed keys and values still refer to their original backing.
pub(super) fn cursor_clone_payloads<'a>(
    types: &'a TypeArena, modules: ModMeta<'_>, sig: &FnSig,
) -> Option<&'a [TyId]> {
    let sid = sig.recv?;
    if sig.name != "clone" || !sig.params.is_empty() || sig.fallible || !sig.errs.is_empty()
        || sig.ret == NO_TY || sig.ret == types.error { return None; }
    let record = &types.structs[sid.0 as usize];
    if types.get(sig.ret) != &Ty::Struct(sid)
        || record.module != sig.module || !table_cursor(record, std_short_name(modules, sig.module), &sig.name) {
        return None;
    }
    let Some((module, _, args)) = &record.generic_origin else { return Some(std::slice::from_ref(&types.str_)) };
    (*module == sig.module && !args.is_empty()
        && !args.iter().any(|&ty| ty == NO_TY || ty == types.error)).then_some(args)
}

pub(super) fn std_collection_payloads<'a>(
    types: &'a TypeArena, modules: ModMeta<'_>, sig: &FnSig,
) -> Option<&'a [TyId]> {
    let sid = sig.recv?;
    let record = &types.structs[sid.0 as usize];
    let (module, name, args) = record.generic_origin.as_ref()?;
    let args = args.as_slice();
    if *module != sig.module || record.module != sig.module || sig.ret == NO_TY || sig.ret == types.error
        || args.iter().any(|&ty| ty == NO_TY || ty == types.error) {
        return None;
    }
    let origin = std_short_name(modules, *module)?;
    if sig.name == "clone" {
        return (origin == "par" && matches!(name.as_str(), "Shared" | "SharedLock" | "OneShot")
            && args.len() == 1 && sig.params.is_empty() && !sig.fallible && sig.errs.is_empty()
            && types.get(sig.ret) == &Ty::Struct(sid)).then_some(args);
    }
    if let [k, v] = args {
        if !sig.params.is_empty() { return None; }
        let exact = match (origin, name.as_str(), sig.name.as_str(), types.get(sig.ret)) {
            ("map", "Map", "into_iter", Ty::Struct(it)) => {
                let result = &types.structs[it.0 as usize];
                result.generic_origin.as_ref().is_some_and(|(m, n, a)| result.module == *m
                    && n == "MapIntoIter" && std_short_name(modules, *m) == Some("map_iter") && a == args)
            }
            ("map_iter", "MapIntoIter", "next", Ty::Opt(inner)) => {
                let Ty::Struct(tuple) = *types.get(*inner) else { return None };
                let pair = &types.structs[tuple.0 as usize];
                pair.name.starts_with("__tup$") && matches!(pair.fields.as_slice(), [a, b] if a.ty == *k && b.ty == *v)
            }
            _ => false,
        };
        return exact.then_some(args);
    }
    let [elem] = args else { return None };
    if origin != "vec" { return None; }
    let exact = match (name.as_str(), sig.name.as_str(), sig.params.as_slice()) {
        ("Vec", "pop", []) | ("VecIntoIter", "next", []) => types.get(sig.ret) == &Ty::Opt(*elem),
        ("Vec", "remove" | "swap_remove" | "_take_slot", [(_, ty, _)]) => *ty == types.u64_ && sig.ret == *elem,
        ("Vec", "take", []) => types.get(sig.ret) == &Ty::Struct(sid),
        ("Vec", "into_iter", []) => {
            let Ty::Struct(it) = *types.get(sig.ret) else { return None };
            let result = &types.structs[it.0 as usize];
            result.module == *module && result.generic_origin.as_ref()
                .is_some_and(|(m, n, a)| m == module && n == "VecIntoIter" && a == args)
        }
        _ => false,
    };
    exact.then_some(args)
}
