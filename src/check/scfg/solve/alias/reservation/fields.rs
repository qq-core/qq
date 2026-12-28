//! Check inline field reads and stores of literal strings on sibling fields.
use super::*;
use crate::ast::{AssignOp, Stmt};

fn sibling(scan: &mut ScalarStore<'_>, mut id: ExprId, mut d: u8) -> bool {
    let c = scan.c;
    while d <= 24 {
        let Expr::Field { base, .. } = *c.program.arena.get_expr(id).0 else { return false };
        let Some(ExprRes::FieldAccess(_, slot)) = c.expr_res.get(&id) else { return false };
        if scan.owner(base) { return *slot as u32 != scan.field; }
        let Ty::Struct(sid) = *c.types.get(c.ty_of(base)) else { return false };
        if c.types.structs[sid.0 as usize].opaque || scan.fuel == 0 { return false; }
        scan.fuel -= 1;
        d += 1;
        id = base;
    }
    false
}

pub(super) fn read(scan: &mut ScalarStore<'_>, id: ExprId, d: u8) -> bool {
    let c = scan.c;
    if matches!(c.expr_res.get(&id), Some(ExprRes::SliceLen)) {
        let Expr::Field { base, .. } = *c.program.arena.get_expr(id).0 else { return false };
        return c.ty_of(base) == c.types.str_ && sibling(scan, base, d + 1);
    }
    sibling(scan, id, d)
}

// A literal string can replace a sibling descriptor without retaining an input view.
pub(super) fn set_literal(scan: &mut ScalarStore<'_>, id: ExprId, d: u8) -> bool {
    let c = scan.c;
    let arena = &c.program.arena;
    if c.ty_of(id) != c.types.void || d >= 24 || scan.fuel == 0 { return false; }
    let Expr::Call { callee, args, .. } = arena.get_expr(id).0 else { return false };
    let [owner, text] = args.as_slice() else { return false };
    if !matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_))) || !scan.owner(owner.value)
        || owner.name.is_some() || text.name.is_some() || c.ty_of(text.value) != c.types.str_
        || !matches!(arena.get_expr(text.value).0, Expr::Str(_))
    { return false; }
    let Some(f) = call_sig(c, *callee) else { return false };
    let [first, param] = f.params.as_slice() else { return false };
    if f.recv.is_some() || f.recv_enum.is_some() || f.ret != c.types.void
        || first.1 != scan.ty || first.2 || param.1 != c.types.str_ || param.2
    { return false; }
    let Some([stmt]) = scalar_body(c, f) else { return false; };
    scan.in_helper(|scan| literal_body(scan, *stmt, &param.0, d))
}

fn literal_body(scan: &mut ScalarStore<'_>, stmt: StmtId, param: &str, d: u8) -> bool {
    let c = scan.c;
    let arena = &c.program.arena;
    scan.fuel -= 1;
    let mut set = arena.get_stmt(stmt).0;
    if let Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } = set {
        let [stmt] = then_body.as_slice() else { return false; };
        if !elifs.is_empty() || !else_body.is_empty() || !scan.value(*cond, d + 1) || scan.fuel == 0 {
            return false;
        }
        scan.fuel -= 1;
        set = arena.get_stmt(*stmt).0;
    }
    let Stmt::Assign { target, op: AssignOp::Set, value } = set else { return false; };
    if c.ty_of(*target) != c.types.str_ || c.ty_of(*value) != c.types.str_
        || !matches!(arena.get_expr(*value).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(value), Some(ExprRes::Local(name)) if name == param)
    { return false; }
    sibling(scan, *target, d + 1)
}
