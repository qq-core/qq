//! A capture-free callback can delegate its record reads to a single helper.
use super::{Branch, Checked, Expr, ExprId, ExprRes, FnId, StmtId, Ty, reader_body, reader_call,
            readonly_text_record, scalar, text_operand};
use crate::ast::Stmt;
use crate::check::scfg::Facts;

// Check both statement and expression branches under the same rules. An arm
// can return early, but cannot defer a call or write outside a scalar local.
fn branch(c: &Checked, fid: FnId, d: u8, cond: ExprId, yes: &[StmtId], elifs: &[Branch], no: &[StmtId]) -> bool {
    let block = |b: &[StmtId]| reads(c, fid, b, d);
    value(c, fid, cond, d) && block(yes) && block(no)
        && elifs.iter().all(|(bind, test, b)| bind.is_none() && value(c, fid, *test, d) && block(b))
}

fn value(c: &Checked, fid: FnId, id: ExprId, depth: u8) -> bool {
    if depth == 0 || !scalar(c, c.ty_of(id)) { return false; }
    let read = |e| text_operand(c, e, depth - 1, Some((fid, 0)));
    match c.program.arena.get_expr(id).0 {
        Expr::IfExpr { cond_bind: None, cond, then_body, elifs, else_body } =>
            branch(c, fid, depth - 1, *cond, then_body, elifs, else_body),
        Expr::Call { callee, args, .. } => {
            let Some(ExprRes::Fn(target)) = c.expr_res.get(callee) else { return false };
            let f = &c.fns[target.0 as usize];
            if f.params.len() != args.len() || !args.iter().all(|a| read(a.value)) { return false; }
            // Only a checked text reader may receive a borrowed field.
            reader_call(c, *callee).is_some() || f.recv.is_none() && f.recv_enum.is_none() && !f.fallible
                && !f.has_trust && !f.has_arena_trust && f.effective_effects().0 == 0
                && f.params.iter().all(|p| scalar(c, p.1))
        }
        _ => read(id),
    }
}

fn reads(c: &Checked, fid: FnId, body: &[StmtId], depth: u8) -> bool {
    if depth == 0 { return false; }
    let read = |e| value(c, fid, e, depth - 1);
    body.iter().all(|&sid| match c.program.arena.get_stmt(sid).0 {
        Stmt::Return(Some(e)) | Stmt::Expr(e) => read(*e),
        Stmt::Assign { target, value, .. } => {
            matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                && matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_))
                && scalar(c, c.ty_of(*target)) && read(*value)
        }
        Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } =>
            branch(c, fid, depth - 1, *cond, then_body, elifs, else_body),
        _ => false,
    })
}

pub(in super::super) fn forwarded(c: &Checked, facts: &Facts, fid: FnId) -> bool {
    let wrapper = &c.fns[fid.0 as usize];
    if wrapper.effective_effects().0 != 0 { return false; }
    let Some(e) = reader_body(c, fid) else { return false };
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(e).0 else { return false };
    let Some(ExprRes::Fn(target)) = c.expr_res.get(callee) else { return false };
    let f = &c.fns[target.0 as usize];
    if f.recv.is_some() || f.recv_enum.is_some() || f.fallible || !f.errs.is_empty()
        || f.has_trust || f.has_arena_trust || f.effective_effects().0 != 0 || f.ret != wrapper.ret
        || args.is_empty() || args.len() != f.params.len() || args.len() + 1 != wrapper.params.len() {
        return false;
    }
    // Exclude the hidden environment, defaults, conversions and implicit cleanup.
    for (i, arg) in args.iter().enumerate() {
        let (name, ty, _) = &wrapper.params[i + 1];
        let Ty::Ptr { inner, is_const: true } = *c.types.get(*ty) else { return false };
        let (base, actual) = match *c.program.arena.get_expr(arg.value).0 {
            Expr::Deref(base) => (base, inner),
            _ => (arg.value, *ty),
        };
        if arg.name.is_some() || f.params[i].1 != actual || c.ty_of(arg.value) != actual
            || c.ty_of(base) != *ty || !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
            || !matches!(c.expr_res.get(&base), Some(ExprRes::Local(n)) if n == name)
            || !readonly_text_record(c, inner) || facts.moves(inner) || facts.owns(inner) { return false; }
    }
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(target.0 as usize) else { return false };
    id == target && reqs.is_empty() && ensures.is_empty() && !body.is_empty() && reads(c, *target, body, 24)
}
