//! Authority and representation requirements for implicit zero storage.
use crate::span::FileId;
use super::{collect::Checker, fx::{FxSet, NO_TY}, safety::thread::is_uninit_struct, *};

#[derive(Clone, Copy, PartialEq, Eq)]
enum ZeroAuthority { Protected, Cleanup }

type ZeroDeclarations = FxSet<(FileId, u32, u32)>;

fn location(span: Span) -> (FileId, u32, u32) { (span.file, span.start, span.end) }

impl Checker<'_> {
    fn zero_declarations(&self) -> ZeroDeclarations {
        self.modules.iter().flat_map(|module| &module.decls).filter_map(|decl| match decl {
            Decl::Struct { zero_valid: Some(_), span, .. } | Decl::Enum { zero_valid: Some(_), span, .. } => Some(location(*span)),
            _ => None,
        }).collect()
    }

    fn close_requires_initializer(&self, ty: TyId, module: usize, origin: Span, declared: &ZeroDeclarations) -> bool {
        // A generic cleanup template is resolved in its receiver's defining module.
        self.explicit_close(ty) && (!declared.contains(&location(origin))
            || self.known_close_fn(ty).is_some_and(|f| self.fns[f.0 as usize].module != module))
    }

    fn zero_authority(&self, from_mod: usize, root: TyId, declared: &ZeroDeclarations) -> Option<ZeroAuthority> {
        if root == NO_TY || !matches!(self.types.get(root), Ty::Struct(_) | Ty::Enum(_) | Ty::Array { len: 1.., .. }) {
            return None;
        }
        let mut seen = FxSet::default();
        let mut pending = Vec::new();
        let mut ty = root;
        loop {
            if ty != NO_TY && seen.insert(ty) {
                match *self.types.get(ty) {
                    Ty::Struct(sid) if !is_uninit_struct(&self.types, self.mod_meta(), sid) => {
                        let si = &self.types.structs[sid.0 as usize];
                        if self.is_foreign_std_no_empty(from_mod, sid) { return Some(ZeroAuthority::Protected); }
                        if self.close_requires_initializer(ty, si.module, self.struct_spans[sid.0 as usize], declared) {
                            return Some(ZeroAuthority::Cleanup);
                        }
                        pending.extend(si.fields.iter().rev().map(|f| f.ty));
                    }
                    Ty::Enum(eid) => {
                        let ei = &self.types.enums[eid.0 as usize];
                        if self.close_requires_initializer(ty, ei.module, self.enum_spans[eid.0 as usize], declared) {
                            return Some(ZeroAuthority::Cleanup);
                        }
                        if let Some(v) = ei.variants.first() {
                            pending.extend(v.fields.iter().rev().map(|f| f.1));
                        }
                    }
                    Ty::Array { inner, len: 1.. } => pending.push(inner),
                    _ => {}
                }
            }
            ty = pending.pop()?;
        }
    }

    // Both direct calls and interface tables use this concrete method body.
    // Check after layout and cleanup resolution, regardless of caller effects.
    pub(super) fn validate_map_entries(&mut self) {
        let mut declared = None;
        for f in &self.fns {
            let Some(ty) = self.map_entry_val(f.id) else { continue };
            let reason = if self.check_nonnull_ty(ty) { "A non-null value requires an initializer." } else {
                match self.zero_authority(f.module, ty, declared.get_or_insert_with(|| self.zero_declarations())) {
                    Some(ZeroAuthority::Protected) => "A protected type requires an initializer.",
                    Some(ZeroAuthority::Cleanup) => "An active cleanup has no matching @zero_valid declaration.",
                    None => continue,
                }
            };
            let span = self.fn_inst_span.get(&f.id).copied().unwrap_or(f.span);
            self.diags.error("E133", span, format!(
                "Map.entry cannot zero-initialize '{}'. {reason} Use Map.get_or_put or Map.set with a value.",
                self.types.display(ty)));
        }
    }
}
