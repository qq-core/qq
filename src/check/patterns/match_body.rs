use super::{Arena, Expr, ExprId, LitField, MatchArm, NO_TY, Span, Stmt, TyId};
use crate::span::{Diag, SourceMap};

const HINT: &str = " (remove ':' before '{ ... }' to write a match arm block)";

pub(super) fn hint(sm: &SourceMap, arena: &Arena, arms: &[MatchArm], tys: &[TyId], void: TyId, error: TyId, diags: &mut [Diag]) {
    for arm in arms {
        let [stmt] = arm.body.as_slice() else { continue; };
        let (Stmt::Expr(id), _) = arena.get_stmt(*stmt) else { continue; };
        let (Expr::StructLit { ty: None, fields }, span) = arena.get_expr(*id) else { continue; };
        let [first, last] = fields.as_slice() else { continue; };
        let ty = tys[id.0 as usize];
        if last.name.is_some() { continue; }
        let binding = first.name.is_some();
        if binding {
            if ty != error || [NO_TY, error, void].contains(&tys[first.value.0 as usize])
                || !unresolved_arg(arena, first, last.value, diags) { continue; }
        } else if ty == NO_TY || ty == error || ty == void
            || tys[first.value.0 as usize] != void || tys[last.value.0 as usize] != ty { continue; }
        let Some(file) = sm.files.get(span.file.0 as usize) else { continue; };
        if file.line_number(arm.span.start) != file.line_number(span.start)
            || !looks_like_block(&file.src, arena, span, first, last) { continue; }
        let site = if binding { span } else { arena.get_expr(first.value).1 };
        if let Some(d) = diags.iter_mut().find(|d| d.code == "E116" && d.span == site && if binding {
            d.msg == "struct literal requires a struct type"
        } else {
            d.msg.starts_with("type mismatch: expected '") && d.msg.ends_with("', got 'void'")
        }) {
            d.msg.push_str(HINT);
        }
    }
}

// A valid record can pass an outer variable with the same name as the field.
// Only the argument itself should have failed, without a competing suggestion.
fn unresolved_arg(arena: &Arena, field: &LitField, call: ExprId, diags: &[Diag]) -> bool {
    let (Expr::Call { args, .. }, span) = arena.get_expr(call) else { return false; };
    let [arg] = args.as_slice() else { return false; };
    let (Expr::Ident(used), site) = arena.get_expr(arg.value) else { return false; };
    if arg.name.is_some() || used == "_" || field.name.as_ref() != Some(used) { return false; }
    let mut inner = diags.iter().filter(|d| d.span.file == span.file
        && (field.name_start..span.end).contains(&d.span.start));
    let Some(d) = inner.next() else { return false; };
    d.code == "E108" && d.span == site && d.fix.is_none() && d.hint.is_none()
        && d.msg.starts_with("undefined identifier '") && inner.next().is_none()
}

fn call_root(arena: &Arena, id: ExprId) -> Option<Span> {
    let (Expr::Call { callee, .. }, _) = arena.get_expr(id) else { return None; };
    let mut id = *callee;
    while let Expr::Field { base, .. } = arena.get_expr(id).0 { id = *base; }
    match arena.get_expr(id) {
        (Expr::Ident(name), span) if name != "with" => Some(span),
        _ => None,
    }
}

fn looks_like_block(raw: &str, arena: &Arena, span: Span, first: &LitField, last: &LitField) -> bool {
    let Some(b) = call_root(arena, last.value) else { return false; };
    let open = span.start as usize;
    let start = first.name_start as usize;
    let last_end = arena.get_expr(last.value).1.end as usize;
    let Some(head) = raw.get(..open) else { return false; };
    if b.file != span.file || last.name_start != b.start || !head.trim_end_matches([' ', '\t']).ends_with(':')
        || !raw.get(open..start).is_some_and(|s| s.trim_ascii_end() == "{")
        || !raw.get(last_end..span.end as usize).is_some_and(|s| s.trim_ascii_start() == "}") { return false; }
    if let Some(name) = &first.name {
        let Some(line) = raw.get(start..b.start as usize).and_then(|s| s.strip_prefix(name.as_str())) else { return false; };
        let rhs = line.trim_ascii_end();
        return rhs.trim_ascii_start().starts_with('=') && !rhs.ends_with(',') && !rhs.contains('\n')
            && !rhs.contains("//") && line[rhs.len()..].contains('\n');
    }
    let Some(a) = call_root(arena, first.value) else { return false; };
    let end = arena.get_expr(first.value).1.end as usize;
    a.file == span.file && first.name_start == a.start
        && raw.get(end..b.start as usize).is_some_and(|s| s.trim_ascii().is_empty() && s.contains('\n'))
}
