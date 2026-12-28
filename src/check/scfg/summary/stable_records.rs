//! Track nominal records whose addresses come from fixed storage in a closed program.
use crate::ast::{BinOp, Expr, ExprId, Stmt};
use crate::check::{Builtin, Checked, ExprRes};
use crate::types::{StructId, Ty, TyId};

const LOCAL: u8 = 1;
const BLOCKED: u8 = 2;
const REACHABLE: u8 = 4;

fn record(c: &Checked, ty: TyId) -> Option<StructId> {
    match *c.types.get(ty) {
        Ty::Struct(sid) => Some(sid),
        _ => None,
    }
}

fn pointer(c: &Checked, ty: TyId) -> Option<StructId> {
    let Ty::Ptr { inner, .. } = *c.types.get(ty) else { return None };
    record(c, inner)
}

fn block(flags: &mut [u8], sid: Option<StructId>) {
    if let Some(sid) = sid { flags[sid.0 as usize] |= BLOCKED; }
}

fn stored(c: &Checked, flags: &mut [u8], ty: TyId) {
    if let Some(sid) = pointer(c, ty) {
        flags[sid.0 as usize] |= REACHABLE;
    } else {
        block(flags, record(c, ty));
    }
}

// A pointer into a table can expire even when its field is never reassigned.
fn types(c: &Checked, flags: &mut [u8]) {
    for (i, ty) in c.types.tys.iter().enumerate() {
        match *ty {
            Ty::Array { inner, .. } | Ty::Slice { inner, .. } | Ty::Opt(inner) => stored(c, flags, inner),
            Ty::Ptr { inner, .. } => block(flags, pointer(c, inner)),
            Ty::Struct(_) => {
                if let Some((_, _, elem)) = c.vec_buf_elem(TyId(i as u32)) { stored(c, flags, elem); }
            }
            _ => {}
        }
    }
    for e in &c.types.enums {
        for v in &e.variants {
            for &(_, ty, _) in &v.fields { stored(c, flags, ty); }
        }
    }
    for (i, r) in c.types.structs.iter().enumerate() {
        for f in &r.fields {
            if matches!(c.types.get(f.ty), Ty::Ptr { .. }) {
                flags[i] |= REACHABLE;
                stored(c, flags, f.ty);
            }
        }
    }
    let mut exclude = |ty| block(flags, record(c, ty).or_else(|| pointer(c, ty)));
    for g in &c.globals { exclude(g.ty); }
    for f in &c.externs {
        for ty in f.params.iter().map(|p| p.1).chain([f.ret]) { exclude(ty); }
    }
    for (_, sid, _) in &c.vtables { block(flags, Some(*sid)); }
}

// Reject casts, calls returning pointers and storage selected by an index.
fn origin(c: &Checked, id: ExprId) -> u8 {
    let expr = |id| c.program.arena.get_expr(id).0;
    match *expr(id) {
        Expr::Ident(_) | Expr::Field { .. } => 0,
        Expr::AddrOf(src) => match (expr(src), c.expr_res.get(&src)) {
            (Expr::Ident(_), Some(ExprRes::Local(_))) => LOCAL,
            (Expr::Field { .. }, Some(ExprRes::FieldAccess(..)))
            | (Expr::Ident(_), Some(ExprRes::SelfField(..) | ExprRes::WithField(..))) => 0,
            _ => BLOCKED,
        },
        Expr::Cast { inner, .. } if matches!(expr(inner), Expr::Int(0)) => 0,
        _ => BLOCKED,
    }
}

fn origins(c: &Checked, flags: &mut [u8]) {
    let arena = &c.program.arena;
    let mut tests = vec![false; arena.exprs.len()];
    for (i, (e, _)) in arena.exprs.iter().enumerate() {
        // A typed store can replace the record without a source-level assignment.
        if let Expr::Call { args, .. } = e
            && let Some(ExprRes::Builtin(b)) = super::resolved_call(c, i as u32)
            && !matches!(b, Builtin::DropVal(_)) {
            for arg in args { block(flags, pointer(c, c.ty_of(arg.value))); }
        }
        if let Expr::Binary { op: BinOp::Eq | BinOp::Ne, lhs, rhs } = e
            && matches!(arena.get_expr(*rhs).0, Expr::Int(0)) {
            tests[lhs.0 as usize] = true;
        }
    }
    for (&id, &ty) in &c.expr_ty {
        if let Expr::Cast { inner, .. } = *arena.get_expr(id).0 && !tests[id.0 as usize] {
            block(flags, pointer(c, c.ty_of(inner)));
        }
        if matches!(c.expr_res.get(&id), Some(ExprRes::Capture(..))) {
            block(flags, record(c, ty).or_else(|| pointer(c, ty)));
        }
        if let Some(sid) = pointer(c, ty) {
            let entry = &mut flags[sid.0 as usize];
            if *entry & BLOCKED == 0 { *entry |= origin(c, id); }
        }
    }
}

pub(super) fn collect(c: &Checked) -> Vec<u8> {
    let mut flags = vec![0; c.types.structs.len()];
    types(c, &mut flags);
    origins(c, &mut flags);
    // A helper can replace the inline fields of a record reached through a stored pointer.
    let mut work: Vec<_> = (0..flags.len()).filter(|&i| flags[i] & (BLOCKED | REACHABLE) != 0).collect();
    while let Some(i) = work.pop() {
        for f in &c.types.structs[i].fields {
            if let Some(StructId(id)) = record(c, f.ty) && flags[id as usize] & BLOCKED == 0 {
                flags[id as usize] |= BLOCKED;
                if flags[id as usize] & REACHABLE == 0 { work.push(id as usize); }
            }
        }
    }
    for (s, _) in &c.program.arena.stmts {
        if let Stmt::Assign { target, .. } = s
            && !matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
        {
            let ty = c.ty_of(*target);
            block(&mut flags, record(c, ty).or_else(|| pointer(c, ty)));
        }
    }
    for f in &c.fns {
        if super::is_close(f) { block(&mut flags, f.recv); }
    }
    flags
}

impl super::Summary {
    pub(in crate::check::scfg) fn stable(&self, c: &Checked, ty: TyId) -> Option<StructId> {
        pointer(c, ty).filter(|s| self.stable_records.get(s.0 as usize).is_some_and(|v| v & (BLOCKED | LOCAL) == LOCAL))
    }
}
