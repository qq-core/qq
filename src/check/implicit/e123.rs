use super::{Checker, ExprId, SCtx, Span, State, VarId};
use crate::ast::{Decl, Module};
use crate::span::EffectOrigin;

impl super::FnSig {
    pub(in crate::check) fn parameter_site(&self, modules: &[Module], index: usize) -> Option<Span> {
        let name = &self.params.get(index)?.0;
        modules[self.module].decls.iter().find_map(|d| match d {
            Decl::Fn(f) if f.span == self.span => f.params.get(index).filter(|p| &p.name == name).map(|p| p.span),
            _ => None,
        })
    }
}

pub(super) fn close_site(sc: &SCtx, st: &State, owner: VarId) -> Option<EffectOrigin> {
    let mut closed = st.closed_paths.iter().filter(|((root, _), _)| *root == owner);
    let ((_, path), entry) = closed.next()?;
    if entry.maybe || closed.next().is_some() { return None; }
    let field = path.strip_prefix('.')?;
    if field.is_empty() || field.contains(['.', '[', ']']) { return None; }
    let name = sc.name_of(owner);
    Some(EffectOrigin {
        span: entry.site?,
        reason: format!("This call closes '{name}{path}'. Leave it live for cleanup of '{name}'."),
        chain: Vec::new(),
    })
}

impl Checker<'_> {
    pub(in crate::check) fn emit_conditional_close(&mut self, sc: &mut SCtx, owner: VarId, id: ExprId, span: Span, msg: String) {
        // A more specific error on this call can already have claimed its diagnostic.
        let next = self.diags.items.len();
        self.emit_e123(sc, id, span, msg);
        if let Some(t) = self.diags.items.get_mut(next).and_then(|d| d.timeline.as_mut()) {
            t.conditional_close = true;
            t.binding = if sc.params.contains_key(&owner) {
                sc.auto.caller.and_then(|f| {
                    let sig = &self.fns[f.0 as usize];
                    let i = (0..sig.params.len()).find(|&i| sc.decl_vids.get(&(0, i as u32 + 1)) == Some(&owner))?;
                    sig.parameter_site(self.modules, i)
                })
            } else {
                sc.auto.ids.get(&owner).map(|&slot| self.drops.implicit.owners[slot].span)
            };
        }
    }
}
