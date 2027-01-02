//! Standard-library type identities shared by validation and both checkers.
use super::{ModMeta, std_short_name};
use crate::check::fx::NO_TY;
use crate::types::{StructId, Ty, TyId, TypeArena};

#[inline] pub(in crate::check) fn is_cell_mod(m: ModMeta<'_>, mi: usize) -> bool { std_short_name(m, mi) == Some("cell") }
pub(in crate::check) fn is_no_sync_struct(types: &TypeArena, m: ModMeta<'_>, sid: StructId) -> bool {
    types.structs.get(sid.0 as usize).is_some_and(|si| si.name == "NoSync" && is_cell_mod(m, si.module))
}
pub(in crate::check) fn cell_generic_elem(types: &TypeArena, m: ModMeta<'_>, sid: StructId, want: &str) -> Option<TyId> {
    types.structs.get(sid.0 as usize).and_then(|si| si.generic_origin.as_ref().and_then(|(orig_m, name, args)| {
        (name == want && args.len() == 1 && is_cell_mod(m, *orig_m)).then_some(args[0])
    }))
}
pub(in crate::check) fn is_cell_struct(types: &TypeArena, m: ModMeta<'_>, sid: StructId) -> bool { cell_generic_elem(types, m, sid, "Cell").is_some() }
pub(in crate::check) fn is_sync_cell_struct(types: &TypeArena, m: ModMeta<'_>, sid: StructId) -> bool { cell_generic_elem(types, m, sid, "SyncCell").is_some() }
pub(in crate::check) fn is_interior_mut_struct(types: &TypeArena, m: ModMeta<'_>, sid: StructId) -> bool { is_cell_struct(types, m, sid) || is_sync_cell_struct(types, m, sid) }

pub(in crate::check) fn has_interior_mut(types: &TypeArena, m: ModMeta<'_>, ty: TyId, seen: &mut Vec<TyId>) -> bool {
    if ty == NO_TY || seen.contains(&ty) { return false; }
    seen.push(ty);
    match *types.get(ty) {
        Ty::Opt(i) | Ty::Array { inner: i, .. } => has_interior_mut(types, m, i, seen),
        Ty::Struct(sid) => is_interior_mut_struct(types, m, sid)
            || types.structs[sid.0 as usize].fields.iter().any(|f| has_interior_mut(types, m, f.ty, seen)),
        Ty::Enum(eid) => types.enums[eid.0 as usize].variants.iter().any(|v| v.fields.iter().any(|(_, ft, _)| has_interior_mut(types, m, *ft, seen))),
        _ => false,
    }
}

pub(in crate::check) fn is_uninit_struct(types: &TypeArena, m: ModMeta<'_>, sid: StructId) -> bool {
    types.structs.get(sid.0 as usize).is_some_and(|si| {
        si.generic_origin.as_ref().is_some_and(|(orig_m, name, args)| {
            name == "Uninit" && args.len() == 1 && std_short_name(m, *orig_m) == Some("mem")
        })
    })
}

pub(in crate::check) fn box_elem(types: &TypeArena, m: ModMeta<'_>, ty: TyId) -> Option<TyId> {
    let Ty::Struct(sid) = *types.get(ty) else { return None };
    let si = types.structs.get(sid.0 as usize)?;
    si.generic_origin.as_ref().and_then(|(orig_m, name, args)| {
        (name == "Box" && args.len() == 1 && std_short_name(m, *orig_m) == Some("box")).then_some(args[0])
    })
}

// Only the element cleanup can close a borrow through owned slot storage.
pub(in crate::check) fn close_payloads<'a>(types: &'a TypeArena, m: ModMeta<'_>, sig: &crate::check::FnSig) -> Option<&'a [TyId]> {
    let sid = sig.recv?;
    let si = types.structs.get(sid.0 as usize)?;
    let (module, _, args) = si.generic_origin.as_ref()?;
    if si.module != sig.module || *module != sig.module || args.iter().any(|&ty| ty == NO_TY || ty == types.error) { return None; }
    if let Some(elem) = crate::check::vec_buf_record(types, sid, |i| &m[i].name, |i| m[i].is_std) {
        return (args.as_slice() == [elem]).then_some(args);
    }
    crate::check::collect::Checker::owns_slots(types, m, sid).then_some(args)
}
