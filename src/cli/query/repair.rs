//! Plan bounded local replacements from typed diagnostics.
//! Recheck the whole group in memory before marking any proposed edit as validated.
use super::{CheckOpts, Checked, LabelPolicy, SdkLookup, check_report::Group, fix, loader};
use crate::ast::{Expr, ExprId, Stmt};
use crate::check::{ExprRes, scfg};
use crate::span::{Diag, Fix, SourceFile, SourceMap, Span};
use std::path::Path;

pub(super) const LIMIT: usize = 4;

fn append(c: &Checked, id: ExprId, at: Span) -> Option<usize> {
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(id).0 else { return None };
    let [arg] = args.as_slice() else { return None };
    let Expr::Field { base, name } = arena.get_expr(*callee).0 else { return None };
    let ExprRes::MethodCall { recv, func } = c.expr_res.get(&id)? else { return None };
    let method = c.fns.get(func.0 as usize)?;
    if name != "push" || base != recv || !c.program.modules[method.module].is_std { return None; }
    c.vec_buf_elem(c.ty_of(*recv))?;
    let (Expr::Ident(_), owner) = arena.get_expr(*recv) else { return None };
    if owner.file != at.file || owner.start != at.start || !matches!(c.expr_res.get(recv)?, ExprRes::Local(_)) {
        return None;
    }
    matches!(arena.get_expr(arg.value).0,
        Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::Ident(_))
        .then_some(owner.start as usize)
}

fn replacement(f: &SourceFile, start: usize, span: Span, explicit: bool) -> Option<Fix> {
    let src = &f.src;
    let at = span.start as usize;
    let end = span.end as usize + ".len".len();
    let read = src.get(at..end)?;
    if !read.ends_with(".len") { return None; }
    let indent = src.get(..start)?.rsplit('\n').next()?;
    let before = src.get(start..at)?;
    let (line, prefix) = before.split_once('\n')?;
    if !indent.trim().is_empty() || prefix.strip_prefix(indent)? != if explicit { "return " } else { "" } {
        return None;
    }
    let newline = if line.ends_with('\r') { "\r\n" } else { "\n" };
    let mut name = "saved_len".to_owned();
    if src.contains(&name) {
        name.push_str(&f.line_number(span.start).to_string());
        if src.contains(&name) { return None; }
    }
    let new = format!("{name} uint={read}{newline}{indent}{before}{name}");
    Some(Fix { line: f.line_number(start as u32), at: start, old: src[start..end].into(), new })
}

fn length(c: &Checked, sm: &SourceMap, row: &Diag) -> Option<Fix> {
    let (at, bind, t) = (row.mutation?, row.binding?, row.timeline.as_ref()?);
    let file = row.span.file;
    if at.file != file || bind.file != file || t.moved.is_some() || t.cleanup.is_some() || t.iteration {
        return None;
    }
    let f = sm.files.get(file.0 as usize)?;
    let line = f.line_number(at.start);
    if line + 1 != f.line_number(row.span.start) || f.line_number(bind.start) >= line { return None; }
    let arena = &c.program.arena;
    for (id, _, _, _, body) in &c.fn_bodies {
        let sig = &c.fns[id.0 as usize];
        if sig.span.file != file || sig.is_mono || sig.ret != c.types.u64_ { continue; }
        let [.., prev, last] = body.as_slice() else { continue };
        let tail = arena.get_stmt(*last).0;
        let (Stmt::Expr(expr) | Stmt::Return(Some(expr))) = tail else { continue };
        let Expr::Field { base, name } = arena.get_expr(*expr).0 else { continue };
        if name != "len" || !matches!(c.expr_res.get(expr), Some(ExprRes::SliceLen)) { continue; }
        let (Expr::Ident(_), view) = arena.get_expr(*base) else { continue };
        if view.file != file || view.start != row.span.start { continue; }
        if !matches!(c.expr_res.get(base)?, ExprRes::Local(_)) || !c.types.is_slice_like(c.ty_of(*base)) {
            return None;
        }
        let Stmt::Expr(call) = arena.get_stmt(*prev).0 else { return None };
        return replacement(f, append(c, *call, at)?, view, matches!(tail, Stmt::Return(_)));
    }
    None
}

fn argument(sm: &SourceMap, row: &Diag) -> Option<Fix> {
    let prefix = row.argument_prefix?;
    let f = sm.files.get(row.span.file.0 as usize)?;
    let at = row.span.start as usize;
    let old = f.src.get(at..row.span.end as usize)?;
    Some(Fix { line: f.line_number(row.span.start), at, old: old.into(), new: format!("{prefix}{old}") })
}

// Only the audited transfer diagnostic records an exact identifier replacement.
fn transfer(sm: &SourceMap, row: &Diag) -> Option<Fix> {
    let span = row.timeline.as_ref()?.edit?;
    if span.file != row.span.file { return None; }
    let f = sm.files.get(span.file.0 as usize)?;
    let at = span.start as usize;
    let old = f.src.get(at..span.end as usize)?;
    let new = row.hint.as_ref()?;
    if new.strip_suffix(".take()")? != old { return None; }
    Some(Fix { line: f.line_number(span.start), at, old: old.into(), new: new.clone() })
}

pub(super) struct Plan<'a> {
    pub opts: CheckOpts,
    pub sdk: SdkLookup<'a>,
    pub shadow: bool,
    pub manifest: Option<&'a Path>,
    pub left: usize,
}

impl Plan<'_> {
    fn trial(&self, group: &mut Group<'_>, batch: &fix::Batch, count: usize) -> bool {
        let mut trial = batch.trial();
        let n = fix::apply_fixes(&mut group.sm, &group.diags, group.files, self.manifest, &mut trial, false);
        if n != count { return false; }
        let labels = LabelPolicy { capture: true, terminal_local: false };
        let Ok(input) = loader::load_inputs(group.files, self.sdk, None, &trial.edits, labels) else { return false };
        let Ok((sm, checked, mut diags)) = loader::check_inputs(input, self.opts, None, false) else { return false };
        if self.opts.safety_cfg_cutover {
            let report = scfg::cutover::run(&checked, &sm, &mut diags);
            if !report.frontend_ok || !report.complete { return false; }
        }
        diags.items.is_empty() && (!self.shadow || scfg::smoke::run(&checked, &sm, group.files).ok)
    }

    pub(super) fn validate(&mut self, group: &mut Group<'_>, c: &Checked, batch: &fix::Batch) {
        let mut edits: Vec<(usize, Span, Option<Fix>)> = Vec::new();
        for (i, row) in group.diags.items.iter().enumerate() {
            if row.fix.is_some() { return; }
            let change = match row.code {
                "E116" => {
                    let Some(fx) = argument(&group.sm, row) else { continue };
                    fx
                }
                "E130" if row.hint.is_none() => {
                    let Some(fx) = length(c, &group.sm, row) else { return };
                    fx
                }
                "E123" => {
                    let Some(fx) = transfer(&group.sm, row) else { continue };
                    fx
                }
                _ => continue,
            };
            if edits.len() == self.left { return; }
            let start = change.at;
            let end = start + change.old.len();
            let span = Span::new(row.span.file, start, end);
            if edits.iter().any(|(_, other, _)| {
                span.file == other.file && span.start < other.end && other.start < span.end
            }) { return; }
            edits.push((i, span, Some(change)));
        }
        if edits.is_empty() { return; }
        self.left -= edits.len();
        for (i, _, change) in &mut edits {
            group.diags.items[*i].fix = change.take();
        }
        let ok = self.trial(group, batch, edits.len());
        for (i, _, _) in edits {
            let row = &mut group.diags.items[i];
            row.validated = ok;
            if !ok { row.fix = None; }
        }
    }
}
