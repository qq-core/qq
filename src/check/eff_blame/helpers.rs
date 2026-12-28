use super::*;
use super::super::safety_util::std_short_name;

pub(super) fn strip_mono(name: &str) -> &str { name.find('$').map_or(name, |i| &name[..i]) }

pub(super) const VEC_LITERAL_ALLOC: &str = "allocating Vec literal requires alloc";

pub(super) fn is_vec_literal_alloc(arena: &Arena, callee: ExprId) -> bool {
    // The lowered call carries the literal's span and a synthetic module name.
    let Expr::Field { base, name } = arena.get_expr(callee).0 else { return false };
    name == "with_cap" && matches!(arena.get_expr(*base).0, Expr::Ident(name) if name == "std/vec")
}

impl Checker<'_> {
    pub(super) fn clean_fn_label(&self, fi: usize) -> String {
        let f = &self.fns[fi];
        if f.is_test { return format!("test \"{}\"", f.name); }
        if f.recv.is_some_and(|s| self.types.owned_invoke(s).is_some())
            || self.fn_captures.contains_key(&f.id) || f.name.starts_with("__clos_") || f.name.starts_with("__lam_")
        {
            return "closure".into();
        }
        let nm = strip_mono(&f.name);
        if let Some(s) = f.recv {
            let si = &self.types.structs[s.0 as usize];
            return format!("{}.{nm}", si.generic_origin.as_ref().map_or(strip_mono(&si.name), |o| o.1.as_str()));
        }
        if let Some(e) = f.recv_enum {
            let ei = &self.types.enums[e.0 as usize];
            return format!("{}.{nm}", ei.generic_origin.as_ref().map_or(strip_mono(&ei.name), |o| o.1.as_str()));
        }
        nm.into()
    }

    pub(super) fn fmt_callee_name(&self, from_mod: usize, fid: FnId) -> String {
        let fi = fid.0 as usize;
        let base = self.clean_fn_label(fi);
        let fmod = self.fns[fi].module;
        if fmod == from_mod { return base; }
        let mn = std_short_name(self.mod_meta(), fmod).unwrap_or(self.modules[fmod].name.as_str());
        format!("{mn}.{base}")
    }

    pub(super) fn fmt_std_struct(&self, sid: StructId) -> String {
        let si = &self.types.structs[sid.0 as usize];
        let mn = std_short_name(self.mod_meta(), si.module).unwrap_or(self.modules[si.module].name.as_str());
        let base = si.generic_origin.as_ref().map_or(strip_mono(&si.name), |o| o.1.as_str());
        format!("{mn}.{base}")
    }
}

impl BlameScan<'_, '_> {
    pub(super) fn fn_value_reason(&self, fid: FnId) -> Option<String> {
        let f = &self.ck.fns[fid.0 as usize];
        let bit = self.bit.0;
        if f.effective_effects().0 & bit == 0 { return None; }
        // Trace inferred effects into private bodies before blaming the reference.
        let inferred = f.is_private && f.declared_effects.0 & bit == 0;
        if inferred && !self.global_init && self.first_call.is_some() { return None; }
        let label = self.ck.fmt_callee_name(self.from_mod, fid);
        Some(format!("taking '{label}' as a function pointer requires {}", self.eff_name))
    }
}
