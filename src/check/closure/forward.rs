//! Scoped callbacks can forward effects from a declared parameter.

use super::{
    Arena, BindingKind, Checker, ClosureBounds, Effects, Expr, ExprId, FnCtx, FnId, Origin, Sources, TyId, declared,
};

impl ClosureBounds {
    fn forwarded(&self, mut link: u32) -> bool {
        if link == 0 { return false; }
        while link != 0 {
            let (Origin::Param(i), next) = self.links[link as usize - 1] else { return false };
            if !self.params[i].forward { return false; }
            link = next;
        }
        true
    }

    fn adapter(&self, link: u32) -> bool {
        link != 0 && matches!(self.links[link as usize - 1],
            (Origin::Lambda(id), 0) if self.adapters.contains(&id))
    }

    pub(super) fn symbolic(&self, link: u32) -> bool {
        self.forwarded(link) || self.adapter(link)
    }

    pub(in crate::check) fn note_adapter(&mut self, fid: FnId, latent: Effects) {
        if !latent.is_empty() { self.adapters.insert(fid); }
    }
}

impl Checker<'_> {
    // An inferred adapter must still carry a conservative signature when
    // stored without its callee identity. A direct call follows the origin.
    pub(in crate::check) fn captured_effects(&self, ty: TyId, kind: BindingKind) -> Effects {
        if let BindingKind::Closure(src, _) = kind && self.closure_bounds.symbolic(src) {
            return declared(&self.types, ty);
        }
        Effects::EMPTY
    }

    // A `..name` term in a function effect list refers to a scoped parameter.
    // Interfaces and erased function values retain the full callback ceiling.
    pub(in crate::check) fn function_effects(&mut self, id: FnId, f: &crate::ast::FnDecl, report: bool) -> Effects {
        let mut out = Effects::EMPTY;
        for name in &f.effects {
            if let Some(bit) = Effects::from_name(name) {
                out = out.union(bit);
            } else if let Some(callback) = name.strip_prefix("..") {
                let param = f.params.iter().enumerate()
                    .find(|(_, p)| p.name == callback && callback != "_" && p.default.is_none())
                    .map(|(i, p)| (i, &p.ty));
                let Some((i, crate::ast::TypeExpr::Closure { effects, owned: false, .. })) = param else {
                    if report {
                        let message = format!("effect '{name}' must name a scoped Fn parameter without a default");
                        self.diags.error("E101", f.span, message);
                    }
                    continue;
                };
                self.closure_bounds.parameter(id, i, true, false);
                let b = &mut self.closure_bounds;
                let (index, ..) = b.slot(id, i).unwrap();
                if b.params[index].forward { continue; }
                b.params[index].forward = true;
                let params = b.forwarded_params.entry(id).or_default();
                params.insert(params.partition_point(|&j| j < i), i);
                let ceiling = b.ceilings.entry(id).or_default();
                for e in effects {
                    if let Some(bit) = Effects::from_name(e) { *ceiling = ceiling.union(bit); }
                }
            } else if report {
                self.diags.error("E101", f.span, format!("unknown effect '{name}'"));
            }
        }
        out
    }

    pub(in crate::check) fn report_forwarded(&mut self) {
        let b = &self.closure_bounds;
        if b.forwarded_params.is_empty() { return; }
        for f in &self.fns {
            let Some(params) = b.forwarded_params.get(&f.id) else { continue };
            for &i in params {
                let Some((slot, ..)) = b.slot(f.id, i) else { continue };
                let (name, ty, _) = &f.params[i];
                let miss = Effects(declared(&self.types, *ty).0 & b.params[slot].deny.0);
                if !miss.is_empty() {
                    let message = format!(
                        "forwarded callback '{name}' allows {} where the body requires a narrower callback",
                        miss.format(),
                    );
                    self.diags.error("E105", f.span, message);
                }
            }
        }
    }

    // Only a choice entirely between forwarded parameters can reuse their effects in a local.
    pub(super) fn stored_sources(&self, arena: &Arena, ctx: &FnCtx, value: ExprId, ty: TyId) -> Sources {
        let b = &self.closure_bounds;
        let link = ctx.closure_origin(arena, value);
        let all = b.values.get(&value).map_or(link, |s| s.all);
        let forwarded = b.forwarded(link);
        let fixed = if forwarded || b.adapter(link) { Effects::EMPTY } else { declared(&self.types, ty) };
        Sources { all, fixed, forwarded, ..Sources::default() }
    }

    pub(in crate::check) fn callback_effects(&self, arena: &Arena, ctx: &FnCtx, value: ExprId, ty: TyId) -> Effects {
        let b = &self.closure_bounds;
        let tracked = match arena.get_expr(value).0 {
            Expr::Lambda { .. } => true,
            Expr::Ident(_) => b.symbolic(ctx.closure_origin(arena, value)),
            Expr::IfExpr { .. } | Expr::MatchExpr { .. } => b.values.get(&value).is_some_and(|s| s.forwarded),
            Expr::Trust { body, .. } => body.last().and_then(|id| b.tails.get(id)).is_some_and(|a| a.sources.forwarded),
            _ => false,
        };
        if tracked { Effects::EMPTY } else { declared(&self.types, ty) }
    }

    // Once a symbolic callback is writable its next invocation may run a
    // different implementation, including on a loop backedge.
    pub(in crate::check) fn callback_write(&self, ctx: &mut FnCtx, kind: BindingKind, ty: TyId) {
        if let BindingKind::Closure(src, _) = kind && self.closure_bounds.symbolic(src) {
            ctx.used_effects = ctx.used_effects.union(declared(&self.types, ty));
        }
    }
}
