//! Scalar setup and inputs to fresh constructors.
use super::*;

impl Checker<'_> {
    // A scalar argument may propagate an error, but cannot return a different
    // owner from the caller. The result still needs its own freshness proof.
    pub(super) fn scalar_constructor_args(&self, arena: &Arena, id: ExprId) -> bool {
        let Expr::Call { callee, args, .. } = arena.get_expr(id).0 else { return false };
        let Some(fid) = self.free_call(id) else { return false };
        if !matches!(arena.get_expr(*callee).0, Expr::Ident(_)) || !matches!(self.expr_res.get(callee), Some(ExprRes::Fn(f)) if *f == fid) {
            return false;
        }
        let f = &self.fns[fid.0 as usize];
        let Some((decl, _, req, ens, body)) = self.fn_bodies.get(fid.0 as usize) else { return false };
        *decl == fid && !body.is_empty() && req.is_empty() && ens.is_empty() && !f.has_trust && !f.has_arena_trust
            && !self.fn_calls_extern.contains(&fid) && (f.declared_effects.0 | f.inferred_effects.0) & Effects::MEM.0 == 0
            && args.len() == f.params.len() && !f.defaults.iter().any(Option::is_some)
            && f.params.iter().all(|&(_, t, fields)| !fields && t != NO_TY && matches!(self.types.get(t), Ty::Int { .. } | Ty::Float { .. } | Ty::Bool))
            && args.iter().all(|arg| self.setup_value(arena, arg.value, true))
    }

    pub(super) fn constructor_call(&self, arena: &Arena, id: ExprId) -> bool {
        Self::simple_call(arena, id) || self.scalar_constructor_args(arena, id)
    }

    // Prefix statements use the narrower grammar without calls.
    fn setup_value(&self, arena: &Arena, id: ExprId, calls: bool) -> bool {
        if !self.number(id) { return false; }
        if matches!(self.expr_res.get(&id), Some(ExprRes::TypeSize(_) | ExprRes::TypeAlign(_))) { return true; }
        let value = |v| self.setup_value(arena, v, calls);
        match *arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) => true,
            Expr::Ident(_) | Expr::Field { .. } => matches!(self.expr_res.get(&id),
                Some(ExprRes::Local(_) | ExprRes::Global(_) | ExprRes::Const(_) | ExprRes::FloatConst(_))),
            Expr::Call { ref args, .. } if matches!(self.expr_res.get(&id), Some(ExprRes::Builtin(Builtin::Cast(_)))) =>
                matches!(args.as_slice(), [arg] if value(arg.value)),
            Expr::Unary { inner, .. } | Expr::Cast { inner, .. } => value(inner),
            Expr::Binary { lhs, rhs, .. } => value(lhs) && value(rhs),
            Expr::Call { .. } if calls => self.scalar_constructor_args(arena, id),
            Expr::Try(inner) if calls => self.expr_has_err[inner.0 as usize]
                && self.expr_ty[inner.0 as usize] == self.expr_ty[id.0 as usize]
                && !matches!(self.expr_res.get(&id), Some(ExprRes::OptTry)) && self.scalar_constructor_args(arena, inner),
            _ => false,
        }
    }

    pub(super) fn scalar_setup(&self, arena: &Arena, sid: StmtId) -> bool {
        let target = match *arena.get_stmt(sid).0 {
            Stmt::DeclVar { value, .. } => return self.stmt_var_ty.get(&sid).is_some_and(|&ty| {
                ty != NO_TY && matches!(self.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
            }) && value.is_none_or(|v| self.setup_value(arena, v, false)),
            Stmt::Assign { target, value, .. } if self.setup_value(arena, value, false) => target,
            Stmt::IncDec { target, .. } => target,
            _ => return false,
        };
        self.number(target) && matches!(arena.get_expr(target).0, Expr::Ident(_))
            && matches!(self.expr_res.get(&target), Some(ExprRes::Local(_) | ExprRes::Global(_)))
    }
}
