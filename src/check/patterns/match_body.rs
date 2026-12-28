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
        if ty == NO_TY || ty == error || ty == void || first.name.is_some() || last.name.is_some()
            || tys[first.value.0 as usize] != void || tys[last.value.0 as usize] != ty { continue; }
        let Some(file) = sm.files.get(span.file.0 as usize) else { continue; };
        if file.line_number(arm.span.start) != file.line_number(span.start)
            || !looks_like_block(&file.src, arena, span, first, last) { continue; }
        let first = arena.get_expr(first.value).1;
        if let Some(d) = diags.iter_mut().find(|d| d.code == "E116" && d.span == first
            && d.msg.starts_with("type mismatch: expected '") && d.msg.ends_with("', got 'void'"))
        {
            d.msg.push_str(HINT);
        }
    }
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
    let Some(a) = call_root(arena, first.value) else { return false; };
    let Some(b) = call_root(arena, last.value) else { return false; };
    let open = span.start as usize;
    let end = arena.get_expr(first.value).1.end as usize;
    let last_end = arena.get_expr(last.value).1.end as usize;
    a.file == span.file && b.file == span.file && first.name_start == a.start && last.name_start == b.start
        && raw.get(..open).is_some_and(|s| s.trim_end_matches([' ', '\t']).ends_with(':'))
        && raw.get(open..a.start as usize).is_some_and(|s| s.trim_ascii_end() == "{")
        && raw.get(end..b.start as usize).is_some_and(|s| s.trim_ascii().is_empty() && s.contains('\n'))
        && raw.get(last_end..span.end as usize).is_some_and(|s| s.trim_ascii_start() == "}")
}
