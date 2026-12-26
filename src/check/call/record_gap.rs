use super::CallSite;
use crate::ast::{Expr, ExprId};
use crate::check::collect::Checker;
use crate::check::fx::FnCtx;
use crate::span::{Fix, Span};
use crate::types::{FnId, Ty};

impl Checker<'_> {
    // Comma-optional arguments can split `Type { ... }` at the last parameter.
    pub(super) fn report_record_gap(&mut self, ctx: &FnCtx, fid: FnId, call: &CallSite<'_>) -> Option<(ExprId, ExprId)> {
        let params = &self.fns[fid.0 as usize].params;
        let last = params.len().checked_sub(1)?;
        let [head, body] = call.args.get(last..)? else { return None };
        if body.name.is_some() { return None; }
        let (_, param, _) = match &head.name {
            Some(label) => params.iter().find(|(name, _, _)| name == label)?,
            None => &params[last],
        };
        let expected = self.types.unwrap_opts(*param);
        if !matches!(self.types.get(expected), Ty::Struct(_)) { return None; }
        let (ty, type_span) = call.arena.get_expr(head.value);
        let (lit, lit_span) = call.arena.get_expr(body.value);
        let (name, qualifier) = match ty {
            Expr::Ident(name) => (name, None),
            Expr::Field { base, name } => (name, Some(*base)),
            _ => return None,
        };
        if !crate::parser::is_upper_ident(name) || type_span.file != lit_span.file
            || !matches!(lit, Expr::StructLit { ty: None, .. }) { return None; }
        let file = self.sm.files.get(type_span.file.0 as usize)?;
        let (start, end) = (type_span.end as usize, lit_span.start as usize);
        let gap = file.src.get(start..end)?;
        if gap.is_empty() || !gap.bytes().all(|b| matches!(b, b' ' | b'\t'))
            || file.src.as_bytes().get(end) != Some(&b'{')
            || file.src.get(start.checked_sub(name.len())?..start) != Some(name.as_str()) { return None; }
        let resolved = if let Some(base) = qualifier {
            let (module, alias) = self.as_mod_prefix(call.arena, ctx, base, name)?;
            if self.has_enum(ctx.module, alias)
                || !matches!(self.find_imported_mod_ro(ctx.module, alias, Self::has_enum), Ok(None))
                || self.has_value(module, name) || self.hidden(ctx.module, module, name) { return None; }
            self.lookup_user_type(module, name)
        } else {
            if self.is_value_ident(ctx, name) || self.has_value(ctx.module, name)
                || !matches!(self.find_imported_mod_ro(ctx.module, name, Self::has_value), Ok(None)) { return None; }
            ctx.type_subst.get(name).copied().or_else(|| self.resolve_unqual_type(ctx.module, name, type_span, false).ok().flatten())
        };
        if resolved != Some(expected) { return None; }
        let fix = Fix { line: 0, at: start, old: gap.into(), new: String::new() };
        self.diags.error_fix("E111", Span::new(type_span.file, start, end),
            "remove whitespace before '{' in this record literal", fix);
        Some((head.value, body.value))
    }
}
