//! Determine effects of dropping a displaced value without specializing a new function.
use crate::ast::{Decl, Module};
use crate::types::{Effects, Ty, TyId, TypeArena};
use crate::check::{collect::Checker, FnId, FnSig, destruction, fx, safety_util::std_short_name};

// An unused generic close can still have declared effects. Reading the
// template keeps this diagnostic independent of specialization order.
fn template_effects(ty: TyId, types: &TypeArena, modules: &[Module]) -> Option<(Effects, bool)> {
    let (mi, name, _) = match *types.get(ty) {
        Ty::Struct(s) => types.structs[s.0 as usize].generic_origin.as_ref()?,
        Ty::Enum(e) => types.enums[e.0 as usize].generic_origin.as_ref()?,
        _ => return None,
    };
    modules.get(*mi)?.decls.iter().find_map(|d| {
        let Decl::Fn(f) = d else { return None };
        if f.name != "close" || f.recv.as_ref() != Some(name) || !f.params.is_empty() || !f.type_params.is_empty() {
            return None;
        }
        let effects = f.effects.iter().filter_map(|s| Effects::from_name(s)).fold(Effects::EMPTY, Effects::union);
        Some((effects, f.fallible || f.ret.is_some() || f.is_pkg || modules[*mi].pkg_item(name)))
    })
}

// These library owners can drop a payload behind a pointer. A borrowed
// lock guard only releases its lock.
fn payloads<'a>(ty: TyId, types: &'a TypeArena, modules: &[Module]) -> Option<&'a [TyId]> {
    let Ty::Struct(s) = *types.get(ty) else { return None };
    let (mi, name, args) = types.structs[s.0 as usize].generic_origin.as_ref()?;
    match (std_short_name(modules, *mi)?, name.as_str()) {
        ("box", "Box") | ("vec", "Vec" | "VecIntoIter") | ("map", "Map") | ("map_iter", "MapIntoIter")
        | ("sync", "Chan") | ("par", "Locked" | "Future"
            | "OneShot" | "Shared" | "SharedLock" | "ReadGuard" | "WriteGuard") => Some(args),
        _ => None,
    }
}

// Follow inline cleanup before structural helpers exist. An unused generic
// close may or may not drop its fields, so mark their effects as conditional.
pub(super) fn cleanup_note(
    ty: TyId, types: &TypeArena, modules: &[Module], fns: &[FnSig],
    drops: &destruction::Destructors, method: impl Fn(TyId) -> Option<FnId>,
) -> Option<String> {
    let mut effects = Effects::EMPTY;
    let mut work = vec![ty];
    let mut possible = Vec::new();
    let mut seen = fx::FxSet::default();
    let mut required = None;
    loop {
        while let Some(t) = work.pop() {
            if t == fx::NO_TY || !seen.insert(t) { continue; }
            let args = payloads(t, types, modules);
            if let Some(items) = args { work.extend_from_slice(items); }
            if let Some(f) = method(t).filter(|f| !drops.helpers.contains_key(f)) {
                let sig = fns.get(f.0 as usize)?;
                // Implicit calls in a private close can acquire effects after this pass.
                if sig.is_private || sig.fallible || !sig.errs.is_empty() || sig.ret != types.void { return None; }
                effects = effects.union(sig.effective_effects());
                // A specialized close can be visible before effect inference finishes.
                if sig.is_mono && args.is_none() { possible.extend(Checker::inline_children(types, modules, t)); }
            } else if let Some((declared, explicit)) = template_effects(t, types, modules) {
                if explicit { return None; }
                effects = effects.union(declared);
                if args.is_none() { possible.extend(Checker::inline_children(types, modules, t)); }
            } else {
                work.extend(Checker::inline_children(types, modules, t));
            }
        }
        effects = Effects(effects.0 & Effects::ENFORCED.0);
        if possible.is_empty() { break; }
        required.get_or_insert(effects);
        std::mem::swap(&mut work, &mut possible);
    }
    if effects.is_empty() { return Some(String::new()); }
    if let Some(base) = required.filter(|&r| r != effects) {
        let mut hint = format!(
            ". If close drops its fields, include 'uses {}' when declaring effects on the enclosing function",
            effects.format(),
        );
        if !base.is_empty() { hint.push_str(&format!(". Otherwise include 'uses {}' for this drop", base.format())); }
        return Some(hint);
    }
    Some(format!(
        ". For this drop, include 'uses {}' when declaring effects on the enclosing function", effects.format()))
}
