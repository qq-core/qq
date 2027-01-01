use super::CallSite;
use crate::ast::{BinOp, Expr, ExprId};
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

    // Only replace a paired arity and operator error. A valid bitwise expression keeps its meaning.
    pub(super) fn missing_comma(&mut self, ctx: &FnCtx, fid: FnId, call: &CallSite<'_>, first: usize) {
        let [count, op] = &self.diags.items[first..] else { return };
        if count.code != "E111" || count.span != call.span || op.code != "E116"
            || count.fix.is_some() || op.fix.is_some() { return; }
        // An owned closure's generated method is an indirect call.
        if self.is_owned_invoke(fid) { return; }
        // A different receiver at this source site may accept the original bitwise expression.
        let sig = &self.fns[fid.0 as usize];
        if (sig.recv.is_some() || sig.recv_enum.is_some())
            && (!ctx.type_subst.is_empty() || call.callee.0 as usize >= ctx.parsed_exprs) { return; }
        let Some(arg) = call.args.last() else { return };
        let (Expr::Binary { op: BinOp::And, lhs, rhs }, span) = call.arena.get_expr(arg.value) else { return };
        if op.span != span || self.expr_ty[arg.value.0 as usize] != self.types.error { return; }
        let (left, a) = call.arena.get_expr(*lhs);
        let (Expr::Ident(name), b) = call.arena.get_expr(*rhs) else { return };
        if !matches!(left, Expr::Int(_) | Expr::Ident(_) | Expr::Call { .. }) || !self.is_local_expr(*rhs)
            || a.file != call.span.file || b.file != a.file { return; }
        let params = &sig.params;
        let i = call.args.len();
        let Ty::Ptr { inner, is_const } = *self.types.get(params[i].1) else { return };
        if self.expr_ty[rhs.0 as usize] != inner || self.expr_ty[lhs.0 as usize] != params[i - 1].1 { return; }
        if !is_const && self.place_qualifiers(call.arena, ctx, *rhs).0 { return; }
        let Some(file) = self.sm.files.get(a.file.0 as usize) else { return };
        // A reflected field index looks like an integer in the tree only.
        let Some(token) = file.src.get(a.start as usize..a.end as usize) else { return };
        match left {
            Expr::Int(_) if !token.as_bytes().first().is_some_and(u8::is_ascii_digit) => return,
            Expr::Ident(name) if name != token => return,
            _ => {}
        }
        let at = a.end as usize;
        let Some(gap) = file.src.get(at..b.start as usize) else { return };
        let Some((tail, addr)) = gap.split_once('\n') else { return };
        if !tail.trim().is_empty() && !tail.trim_start().starts_with("//")
            || addr.contains('\n') || addr.trim() != "&" || file.line_number(a.start) != file.line_number(a.end) {
            return;
        }
        // An extra ')' after the name means the comma would go inside a grouped expression.
        if file.src.get(b.start as usize..b.end as usize) != Some(name.as_str()) { return; }
        let Some(rest) = file.src.get(b.end as usize..call.span.end as usize) else { return };
        if !rest.strip_suffix(')').is_some_and(|s| matches!(s.trim(), "" | ",")) { return; }
        self.diags.items.truncate(first);
        let fix = Fix { line: 0, at, old: String::new(), new: ",".into() };
        self.diags.error_fix("E111", Span::new(a.file, at, at),
            "insert ',' before the next argument. Without it, '&' means bitwise AND", fix);
    }
}
