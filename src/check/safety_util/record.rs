//! Storage policy and identity for SDK records.
use super::*;
use super::super::safety::thread::{is_interior_mut_struct, is_uninit_struct};

impl Checker<'_> {
    pub(in super::super) fn map_entry_val(&self, func: FnId) -> Option<TyId> {
        let sig = &self.fns[func.0 as usize];
        if sig.name != "entry" { return None; }
        let si = &self.types.structs[sig.recv?.0 as usize];
        if si.module != sig.module { return None; }
        let (orig_m, orig_name, args) = si.generic_origin.as_ref()?;
        let [_, value] = args.as_slice() else { return None };
        (orig_name == "Map" && std_short_name(self.mod_meta(), *orig_m) == Some("map")).then_some(*value)
    }
}

fn protected_record(ck: &Checker<'_>, sid: StructId) -> bool {
    let si = &ck.types.structs[sid.0 as usize];
    let m = ck.mod_meta();
    if si.module >= m.len() || si.name.starts_with("__tup$") { return false; }
    // Some scalar fields encode a handle or a checked cursor.
    match (std_short_name(m, si.module), si.name.as_str()) {
        (Some("sync"), "Atomic" | "SpinLock" | "Once" | "WaitGroup" | "Cancel")
        | (Some("json"), "Parser") | (Some("csv"), "Reader") | (Some("xml"), "AttrIter" | "Scanner")
        | (Some("log"), "FdSink") | (Some("gzip"), "BR") | (Some("par"), "FibArg")
        | (Some("crypto"), "Sha256") | (Some("sha3"), "Sponge")
        | (Some("sha512"), "Sha512") | (Some("tls13"), "TrafficState") => return true,
        (Some("web" | "webgl" | "webaudio"), _) if si.field_index("id").is_some() => return true,
        _ => {}
    }
    is_interior_mut_struct(&ck.types, m, sid) || is_uninit_struct(&ck.types, m, sid)
        || ck.explicit_close_recv(&Ty::Struct(sid))
}

pub(super) fn protected(ck: &Checker<'_>, sid: StructId) -> bool {
    if protected_record(ck, sid) { return true; }
    let si = &ck.types.structs[sid.0 as usize];
    let mut seen = Vec::new();
    si.fields.iter().any(|f| contains_ptr(&ck.types, f.ty, &mut seen, Some(ck)))
}

// Borrow analysis asks about mutable pointers. SDK records also protect read-only views
// paired with cursors and inline storage that permits mutation through shared references.
pub(super) fn contains_ptr(types: &TypeArena, ty: TyId, seen: &mut Vec<TyId>, sdk: Option<&Checker<'_>>) -> bool {
    if ty == NO_TY { return false; }
    match *types.get(ty) {
        Ty::Ptr { is_const, .. } | Ty::Slice { is_const, .. } => !is_const || sdk.is_some(),
        Ty::Iface(_) | Ty::Bytes | Ty::Closure { .. } => true,
        Ty::Array { len: 0, .. } if sdk.is_some() => false,
        Ty::Opt(i) | Ty::Array { inner: i, .. } => contains_ptr(types, i, seen, sdk),
        Ty::Struct(_) | Ty::Enum(_) if seen.contains(&ty) => false,
        Ty::Struct(s) => {
            seen.push(ty);
            sdk.is_some_and(|ck| protected_record(ck, s))
                || types.structs[s.0 as usize].fields.iter().any(|f| contains_ptr(types, f.ty, seen, sdk))
        }
        Ty::Enum(e) => {
            seen.push(ty);
            sdk.is_some_and(|ck| ck.explicit_close(ty))
                || types.enums[e.0 as usize].variants.iter().any(|v| {
                    v.fields.iter().any(|(_, ft, _)| contains_ptr(types, *ft, seen, sdk))
                })
        }
        _ => false,
    }
}
