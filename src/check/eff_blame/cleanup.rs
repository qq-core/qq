//! Choose a written cleanup site independently of the cleanup planner's storage order.
use super::*;

impl BlameScan<'_, '_> {
    pub(super) fn implicit_cleanup(&self, fi: usize) -> Option<(Span, String)> {
        if self.plain { return None; }
        let (sig, drops) = (&self.ck.fns[fi], &self.ck.drops.implicit);
        let mut first: Option<(Span, FnId)> = None;
        let mut field: Option<(u32, Span, FnId)> = None;
        let kind = "implicit cleanup";
        for (i, o) in drops.owners.iter().enumerate() {
            if o.caller != sig.id { continue; }
            let Some(cf) = o.method.filter(|&cf| self.cleanup_requires(cf, o.trusted)) else { continue; };
            let mut span = o.span;
            if let Some((rank, site)) = o.field_origin(self.arena, self.bit == Effects::MEM) {
                // A reference can disarm the field before the first live replacement.
                if field.as_ref().is_none_or(|hit| rank < hit.0) { field = Some((rank, site, cf)); }
                continue;
            }
            if span == sig.span
                && let Some(pi) = (0..sig.params.len()).find(|&pi| drops.by_site.get(&implicit::Binding::Param(sig.id, pi)) == Some(&i))
                && let Some(p) = self.ck.modules[self.from_mod].decls.iter().find_map(|d| match d {
                    Decl::Fn(fd) if fd.span == sig.span => fd.params.get(pi),
                    _ => None,
                }) { span = p.span; }
            if first.is_none_or(|(prev, id)| {
                if span.file != prev.file { return span.file == sig.span.file; }
                if span.start != prev.start { return span.start < prev.start; }
                // Both stages order direct calls first, then compare unquoted labels.
                cf != id && self.cleanup_label(cf) < self.cleanup_label(id)
            }) {
                first = Some((span, cf));
            }
        }
        let (span, cf) = first.or_else(|| field.map(|(_, site, cf)| (site, cf)))?;
        Some((span, self.cleanup_reason(cf, kind)))
    }
}
