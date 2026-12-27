use super::{Checker, FnCtx, Span, is_qualifier_ident};

impl Checker<'_> {
    pub(in crate::check) fn resolve_imported_mod(
        &mut self,
        mi: usize,
        name: &str,
        span: Span,
        report: bool,
        pred: fn(&Self, usize, &str) -> bool,
    ) -> Result<Option<usize>, ()> {
        self.resolve_imported_at((mi, None), name, (span, report), pred)
    }

    pub(in crate::check) fn resolve_imported_body(
        &mut self,
        ctx: &FnCtx,
        name: &str,
        span: Span,
        pred: fn(&Self, usize, &str) -> bool,
    ) -> Result<Option<usize>, ()> {
        self.resolve_imported_at((ctx.module, Some(ctx)), name, (span, ctx.report), pred)
    }

    fn resolve_imported_at(
        &mut self,
        (mi, ctx): (usize, Option<&FnCtx>),
        name: &str,
        (span, report): (Span, bool),
        pred: fn(&Self, usize, &str) -> bool,
    ) -> Result<Option<usize>, ()> {
        match self.find_imported_mod_ro(mi, name, pred) {
            Ok(v) => Ok(v),
            Err((a, b)) => {
                if report {
                    let message = match (
                        self.ambiguity_qualifier(mi, a, name, ctx),
                        self.ambiguity_qualifier(mi, b, name, ctx),
                    ) {
                        (Some(a), Some(b)) => {
                            let (a, b) = if a < b { (a, b) } else { (b, a) };
                            format!(
                                "ambiguous symbol '{name}', qualify as '{a}.{name}' or '{b}.{name}'"
                            )
                        }
                        _ => format!(
                            "ambiguous symbol '{name}', use separate import aliases to qualify it"
                        ),
                    };
                    self.diags.error("E118", span, message);
                }
                Err(())
            }
        }
    }

    fn ambiguity_qualifier(
        &self,
        mi: usize,
        owner: usize,
        name: &str,
        ctx: Option<&FnCtx>,
    ) -> Option<&str> {
        let module = self.modules[owner].name.as_str();
        let resolves = |qual: &str| {
            self.lookup_member_mod(mi, qual, name) == Some(owner)
                && is_qualifier_ident(qual)
                && !self.qualifier_shadowed(mi, qual, ctx)
        };
        if resolves(module) {
            return Some(module);
        }
        self.mod_aliases[mi]
            .keys()
            .map(String::as_str)
            .filter(|alias| resolves(alias))
            .min()
    }

    // A qualified value can be parsed as a receiver, enum variant, or type property.
    fn qualifier_shadowed(&self, mi: usize, name: &str, ctx: Option<&FnCtx>) -> bool {
        let has_type = |s: &Self, m, n: &str| s.has_type(m, n) || s.has_generic_type(m, n);
        ctx.is_some_and(|c| self.is_value_ident(c, name) || c.type_subst.contains_key(name))
            || self.declared_value(mi, name)
            || self.types.scalar_by_name(name).is_some()
            || has_type(self, mi, name)
            || !matches!(self.find_imported_mod_ro(mi, name, has_type), Ok(None))
            || self.resolve_prelude_mod(mi, name, has_type).is_some()
    }
}
