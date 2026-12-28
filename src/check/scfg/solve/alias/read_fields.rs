//! Fields a direct call can reach through a record parameter.
use super::super::super::summary::call_summary;
use super::*;
use crate::ast::{Stmt, StmtId};
use crate::check::FnSig;
use crate::types::{Effects, StructId, TyId};

fn plain(c: &Checked, facts: &Facts, ty: TyId) -> bool {
    (ty.0 as usize) < c.types.tys.len()
        && ty != c.types.error
        && !facts.escape(ty)
        && !facts.owns(ty)
        && !facts.moves(ty)
}

fn body<'a>(c: &'a Checked, facts: &Facts, sig: &FnSig, args: usize) -> Option<&'a [StmtId]> {
    if args != sig.params.len()
        || sig.recv_enum.is_some()
        || sig.has_trust
        || sig.has_arena_trust
        || sig.fallible
        || sig.effective_effects().0 & !(Effects::ALLOC.0 | Effects::DIV.0) != 0
        || !plain(c, facts, sig.ret)
        || sig.params.iter().any(|p| p.2)
        || sig.defaults.iter().any(Option::is_some)
    {
        return None;
    }
    let (fid, _, req, ens, stmts) = c.fn_bodies.get(sig.id.0 as usize)?;
    (*fid == sig.id && req.is_empty() && ens.is_empty() && !stmts.is_empty()).then_some(stmts)
}

pub(super) fn mask(
    c: &Checked,
    facts: &Facts,
    sum: &Summary,
    call: ExprId,
    read: &AliasPlace,
    write: &AliasPlace,
) -> Option<u64> {
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else {
        return None;
    };
    let sig = call_sig(c, *callee)?;
    if sig.recv.is_some() {
        return None;
    }
    let stmts = body(c, facts, sig, args.len())?;
    let actual = |p: &AliasPlace| {
        let a = actual_args(c, call.0).nth(p.group)?;
        let Expr::AddrOf(leaf) = *arena.get_expr(a.expr).0 else {
            return None;
        };
        (p.expr == Some(a.expr)).then_some((a.param?, leaf))
    };
    let ((r, leaf), (w, dst)) = actual(read).zip(actual(write))?;
    if r == w
        || sig
            .params
            .iter()
            .enumerate()
            .any(|(i, p)| i != r && i != w && !plain(c, facts, p.1))
    {
        return None;
    }
    let (name, ty, _) = sig.params.get(r)?;
    let Ty::Ptr { inner, is_const } = *c.types.get(*ty) else {
        return None;
    };
    if is_const == read.mutable {
        return None;
    }
    let Ty::Struct(sid) = *c.types.get(inner) else {
        return None;
    };
    if name == "_"
        || sig.params.iter().filter(|p| p.0 == *name).count() != 1
        || c.types.structs[sid.0 as usize].opaque
        || c.ty_of(leaf) != inner
        || !matches!(c.types.get(sig.params.get(w)?.1),
            Ty::Ptr { inner, is_const: false } if *inner == c.ty_of(dst))
    {
        return None;
    }
    let mut scan = Scan {
        c,
        facts,
        sum,
        formal: Some((name, *ty)),
        sid,
        fields: 0,
        remaining: 128,
    };
    scan.block(stmts).then_some(scan.fields)
}

struct Scan<'a> {
    c: &'a Checked,
    facts: &'a Facts,
    sum: &'a Summary,
    formal: Option<(&'a str, TyId)>, // None scans the method receiver.
    sid: StructId,
    fields: u64,
    remaining: usize,
}

impl Scan<'_> {
    fn block(&mut self, stmts: &[StmtId]) -> bool {
        if stmts.len() > self.remaining {
            return false;
        }
        self.remaining -= stmts.len();
        stmts
            .iter()
            .all(|&s| match self.c.program.arena.get_stmt(s).0 {
                Stmt::Expr(e) | Stmt::Return(Some(e)) => self.expr(*e),
                Stmt::Return(None) => true,
                Stmt::IncDec { target, .. } => self.expr(*target),
                Stmt::Assign { target, value, .. } => self.expr(*target) && self.expr(*value),
                Stmt::DeclVar { name, value, .. } => {
                    // Stage 0 resolves locals by name. Keep shadowing conservative in both stages.
                    !self.formal.is_some_and(|(n, _)| n == name)
                        && value.is_none_or(|e| self.expr(e))
                }
                Stmt::If {
                    cond_bind: None,
                    cond,
                    then_body,
                    elifs,
                    else_body,
                } => {
                    self.expr(*cond)
                        && self.block(then_body)
                        && elifs.iter().all(|(bind, cond, stmts)| {
                            bind.is_none() && self.expr(*cond) && self.block(stmts)
                        })
                        && self.block(else_body)
                }
                _ => false,
            })
    }

    fn formal(&self, id: ExprId) -> bool {
        self.formal.is_some_and(|(name, ty)| {
            self.c.ty_of(id) == ty
                && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(n)) if n == name)
        })
    }

    fn field(&mut self, sid: StructId, field: usize) -> bool {
        if sid != self.sid
            || field >= 63
            || field >= self.c.types.structs[sid.0 as usize].fields.len()
        {
            return false;
        }
        self.fields |= 1 << field;
        true
    }

    fn expr(&mut self, id: ExprId) -> bool {
        if self.remaining == 0 {
            return false;
        }
        self.remaining -= 1;
        let c = self.c;
        let arena = &c.program.arena;
        let res = c.expr_res.get(&id);
        // A resolved constant selection has no runtime receiver.
        if matches!(arena.get_expr(id).0, Expr::Ident(_) | Expr::Field { .. })
            && matches!(
                res,
                Some(
                    ExprRes::Const(_)
                        | ExprRes::FloatConst(_)
                        | ExprRes::ConstStr(_)
                        | ExprRes::TypeSize(_)
                        | ExprRes::TypeAlign(_)
                )
            )
        {
            return true;
        }
        match *arena.get_expr(id).0 {
            Expr::Int(_)
            | Expr::Float(_)
            | Expr::Char(_)
            | Expr::Bool(_)
            | Expr::Str(_)
            | Expr::None => true,
            Expr::Ident(_) => match res {
                Some(ExprRes::Local(name)) => {
                    self.formal.map_or(name != "self", |(n, _)| n != name)
                }
                Some(ExprRes::SelfField(sid, field)) if self.formal.is_none() => {
                    self.field(*sid, *field)
                }
                _ => false,
            },
            Expr::Field { base, .. } => {
                // The explicit dereference and implicit field dereference select the same record.
                let src = match *arena.get_expr(base).0 {
                    Expr::Deref(p) => p,
                    _ => base,
                };
                if self.formal(src) {
                    matches!(res, Some(ExprRes::FieldAccess(sid, field)) if self.field(*sid, *field))
                } else {
                    self.expr(base)
                }
            }
            Expr::AddrOf(inner)
            | Expr::Deref(inner)
            | Expr::Unary { inner, .. }
            | Expr::Cast { inner, .. } => self.expr(inner),
            Expr::Binary { lhs, rhs, .. }
            | Expr::Index {
                base: lhs,
                idx: rhs,
                ..
            } => self.expr(lhs) && self.expr(rhs),
            Expr::StructLit { ref fields, .. } if plain(c, self.facts, c.ty_of(id)) => {
                fields.iter().all(|f| self.expr(f.value))
            }
            Expr::Call {
                callee, ref args, ..
            } => self.call(id, callee, args.len()) && args.iter().all(|a| self.expr(a.value)),
            _ => false,
        }
    }

    fn call(&mut self, id: ExprId, callee: ExprId, args: usize) -> bool {
        let c = self.c;
        let Some(sig) = call_sig(c, callee) else {
            return false;
        };
        if sig.params.len() != args || sig.fallible {
            return false;
        }
        let cs = call_summary(c, self.sum, id.0);
        if cs.ret_all || cs.glob_all || cs.glob_p | cs.glob_mut | cs.invoke_p != 0 {
            return false;
        }
        match c.expr_res.get(&callee) {
            Some(ExprRes::Fn(_)) => sig.recv.is_none() && sig.recv_enum.is_none(),
            Some(ExprRes::MethodCall { recv, .. })
                if matches!(c.program.arena.get_expr(callee).0,
                Expr::Field { base, .. } if *base == *recv) =>
            {
                if !self.formal(*recv) {
                    return self.expr(*recv);
                }
                // A read-only concrete method on the whole formal contributes its own field mask.
                if sig.recv != Some(self.sid)
                    || (cs.mut_p | cs.scalar_mut | cs.close_p | cs.reset_p) != 0
                    || sig.params.iter().any(|p| !plain(c, self.facts, p.1))
                {
                    return false;
                }
                let Some(stmts) = body(c, self.facts, sig, args) else {
                    return false;
                };
                let formal = self.formal.take();
                let ok = self.block(stmts);
                self.formal = formal;
                ok
            }
            _ => false,
        }
    }
}
