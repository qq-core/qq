//! Resolve explicit Wasm exports for Stage 0's native check command.
use crate::check::{Checked, FnSig};
use crate::types::{FnId, Ty};
use std::collections::{HashMap, HashSet};

fn eligible(f: &FnSig) -> bool {
    f.module == 0 && f.recv.is_none() && f.recv_enum.is_none() && !f.is_mono
        && !f.is_test && !f.fallible && !f.is_private && !f.name.starts_with('_')
}

fn is_scalar(ty: &Ty) -> bool {
    matches!(ty, Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
}

// Wasm code generation is delegated to Selfhost. Keep this resolver in parity with wasm_abi.qq.
pub(super) fn resolve(c: &Checked, names: &[&str]) -> Result<Vec<FnId>, String> {
    let root: HashMap<_, _> = c.fns.iter().filter(|f| eligible(f))
        .map(|f| (f.name.as_str(), f)).collect();
    let mut marked = HashSet::with_capacity(names.len());
    let mut roots = Vec::with_capacity(names.len());
    for &name in names {
        let error = |reason: &str| format!("wasm export {name}: {reason}");
        if matches!(name, "memory" | "main" | "qq_alloc" | "qq_free" | "qq_last_err") {
            return Err(error("reserved name"));
        }
        let f = root.get(name).ok_or_else(|| error("expected a public non-fallible root function"))?;
        if !marked.insert(f.id) { return Err(error("duplicate name")); }
        if f.params.iter().any(|(_, ty, _)| !is_scalar(c.types.get(*ty))) {
            return Err(error("expected scalar parameters"));
        }
        let ret = c.types.get(f.ret);
        if !matches!(ret, Ty::Void) && !is_scalar(ret) {
            return Err(error("expected a scalar or void result"));
        }
        roots.push(f.id);
    }
    Ok(roots)
}
