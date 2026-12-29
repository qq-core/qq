//! Check scalar comparisons over record fields and borrowed lookup tables.
use super::{Branch, Checked, Expr, ExprId, ExprRes, FnId, Inputs, Reader, StmtId, Ty, input_field,
            reader_body, reader_call, reader_stmts, readonly_text_record, scalar, text_operand};
use crate::ast::Stmt;
use crate::check::scfg::Facts;

// Only the integer index comes from the callback input. The text comes from
// a vector field of a captured const pointer, possibly forwarded to a helper.
fn table_text(c: &Checked, inputs: Inputs, id: ExprId) -> bool {
    let (fid, kind) = inputs;
    if kind == Reader::Helper || c.ty_of(id) != c.types.str_ { return false; }
    let expr = |e| c.program.arena.get_expr(e).0;
    let Expr::Field { base: row, .. } = *expr(id) else { return false };
    let Expr::Index { base, idx, .. } = *expr(row) else { return false };
    let Expr::Field { base: root, .. } = *expr(base) else { return false };
    let Expr::Field { base: arg, name } = expr(idx) else { return false };
    if !scalar(c, c.ty_of(idx)) || !input_field(c, inputs, idx, *arg, name)
        || !matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
        || !matches!(c.expr_res.get(&base), Some(ExprRes::FieldAccess(..)))
        || !matches!(c.vec_buf_elem(c.ty_of(base)), Some((_, false, ty)) if ty == c.ty_of(row))
        || !matches!(c.types.get(c.ty_of(row)), Ty::Struct(_))
        || !matches!(expr(root), Expr::Ident(_))
        || !matches!(c.types.get(c.ty_of(root)), Ty::Ptr { is_const: true, .. }) { return false; }
    match c.expr_res.get(&root) {
        Some(ExprRes::Capture(..)) => kind == Reader::Literal,
        Some(ExprRes::Local(name)) => kind == Reader::Table && c.fns[fid.0 as usize].params.first()
            .is_some_and(|p| &p.0 == name && p.1 == c.ty_of(root)),
        _ => false,
    }
}

// Check both statement and expression branches under the same rules. An arm
// can return early, but cannot defer a call or write outside a scalar local.
fn branch(c: &Checked, inputs: Inputs, d: u8, cond: ExprId, yes: &[StmtId], elifs: &[Branch], no: &[StmtId]) -> bool {
    let block = |b: &[StmtId]| reads(c, inputs, b, d);
    value(c, inputs, cond, d) && block(yes) && block(no)
        && elifs.iter().all(|(bind, test, b)| bind.is_none() && value(c, inputs, *test, d) && block(b))
}

fn value(c: &Checked, inputs: Inputs, id: ExprId, depth: u8) -> bool {
    if depth == 0 || !scalar(c, c.ty_of(id)) { return false; }
    let read = |e| text_operand(c, e, depth - 1, Some(inputs));
    match c.program.arena.get_expr(id).0 {
        Expr::IfExpr { cond_bind: None, cond, then_body, elifs, else_body } =>
            branch(c, inputs, depth - 1, *cond, then_body, elifs, else_body),
        Expr::Call { callee, args, .. } => {
            let Some(ExprRes::Fn(target)) = c.expr_res.get(callee) else { return false };
            let f = &c.fns[target.0 as usize];
            if f.params.len() != args.len() || !args.iter().all(|a| read(a.value) || table_text(c, inputs, a.value)) { return false; }
            // Only a checked text reader may receive a borrowed field.
            reader_call(c, *callee).is_some() || f.recv.is_none() && f.recv_enum.is_none() && !f.fallible
                && !f.has_trust && !f.has_arena_trust && f.effective_effects().0 == 0
                && f.params.iter().all(|p| scalar(c, p.1))
        }
        _ => read(id),
    }
}

fn reads(c: &Checked, inputs: Inputs, body: &[StmtId], depth: u8) -> bool {
    if depth == 0 { return false; }
    let read = |e| value(c, inputs, e, depth - 1);
    body.iter().all(|&sid| match c.program.arena.get_stmt(sid).0 {
        Stmt::Return(Some(e)) | Stmt::Expr(e) => read(*e),
        Stmt::Assign { target, value, .. } => {
            matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                && matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_))
                && scalar(c, c.ty_of(*target)) && read(*value)
        }
        Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } =>
            branch(c, inputs, depth - 1, *cond, then_body, elifs, else_body),
        _ => false,
    })
}

pub(in super::super) fn compare(c: &Checked, facts: &Facts, fid: FnId, captures: bool) -> bool {
    let wrapper = &c.fns[fid.0 as usize];
    if wrapper.effective_effects().0 != 0 || wrapper.params.len() < 2 { return false; }
    for &(_, ty, _) in &wrapper.params[1..] {
        let Ty::Ptr { inner, is_const: true } = *c.types.get(ty) else { return false };
        if !readonly_text_record(c, inner) || facts.moves(inner) || facts.owns(inner) { return false; }
    }
    let Some(body) = reader_stmts(c, fid) else { return false };
    if captures && !body.is_empty() && reads(c, (fid, Reader::Literal), body, 24) { return true; }

    let Some(e) = reader_body(c, fid) else { return false };
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(e).0 else { return false };
    let Some(ExprRes::Fn(target)) = c.expr_res.get(callee) else { return false };
    let f = &c.fns[target.0 as usize];
    let start = usize::from(captures);
    if f.effective_effects().0 != 0 || f.ret != wrapper.ret || args.len() != f.params.len()
        || args.len() + 1 != wrapper.params.len() + start { return false; }
    if captures {
        let ctx = &args[0];
        if ctx.name.is_some() || !matches!(c.program.arena.get_expr(ctx.value).0, Expr::Ident(_))
            || !matches!(c.expr_res.get(&ctx.value), Some(ExprRes::Capture(..)))
            || !matches!(c.types.get(f.params[0].1), Ty::Ptr { is_const: true, .. })
            || c.ty_of(ctx.value) != f.params[0].1 { return false; }
    }
    // Exclude defaults, conversions and implicit cleanup on forwarded records.
    for (i, arg) in args[start..].iter().enumerate() {
        let (name, ty, _) = &wrapper.params[i + 1];
        let Ty::Ptr { inner, .. } = *c.types.get(*ty) else { return false };
        let (base, actual) = match *c.program.arena.get_expr(arg.value).0 {
            Expr::Deref(base) => (base, inner),
            _ => (arg.value, *ty),
        };
        if arg.name.is_some() || f.params[i + start].1 != actual || c.ty_of(arg.value) != actual
            || c.ty_of(base) != *ty || !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
            || !matches!(c.expr_res.get(&base), Some(ExprRes::Local(n)) if n == name) { return false; }
    }
    let Some(body) = reader_stmts(c, *target) else { return false };
    let kind = if captures { Reader::Table } else { Reader::Helper };
    !body.is_empty() && reads(c, (*target, kind), body, 24)
}
