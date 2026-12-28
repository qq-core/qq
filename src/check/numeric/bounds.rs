//! Integer range proofs for loop indices and bounded expressions.
use super::*;

impl Checker<'_> {
    fn bounded_index(&self, ctx: &FnCtx, id: ExprId) -> bool {
        matches!(self.expr_res.get(&id), Some(ExprRes::Local(name))
            if ctx.local(name).is_some_and(|v| v.2 == BindingKind::Loop { fits_int: true }))
    }

    fn nonnegative_int(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> bool {
        let ty = self.expr_ty[id.0 as usize];
        if ty == NO_TY { return false; }
        if matches!(self.types.get(ty), Ty::Int { bits: 8 | 16 | 32, signed: false }) { return true; }
        self.known_number(arena, id).is_some_and(|n| n <= i64::MAX as u64) || self.bounded_index(ctx, id)
    }

    fn check_range_bound(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId) -> bool {
        let before = self.diags.items.len();
        self.check_bound(arena, ctx, id, "range bound");
        if !ctx.report || self.diags.items.len() != before { return false; }
        let ty = self.expr_ty[id.0 as usize];
        if ty == NO_TY || !self.types.is_signed(ty) { return self.nonnegative_int(arena, ctx, id); }
        if self.result_bound(arena, id, ty).is_some() { return true; }
        self.diags.error("E116", arena.get_expr(id).1,
            "signed range bound may be negative. Check that it is nonnegative, then use 'as uint'");
        false
    }

    pub(in super::super) fn bind_range(&mut self, arena: &Arena, ctx: &mut FnCtx, var: &str, lo: ExprId, hi: ExprId) {
        let lo_fits = self.check_range_bound(arena, ctx, lo);
        let hi_fits = self.check_range_bound(arena, ctx, hi);
        // Exclusive range invariants can observe both endpoints, even lo on an empty range.
        let fits_int = lo_fits && hi_fits;
        ctx.push_scope();
        ctx.bind(var, self.types.u64_, BindingKind::Loop { fits_int });
    }

    // Both operands are in [0, INT64_MAX], so the difference fits int.
    pub(in super::super) fn fits_index(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> bool {
        match *arena.get_expr(id).0 {
            Expr::Binary { op: BinOp::Sub, lhs, rhs } =>
                self.bounded_index(ctx, lhs) && self.nonnegative_int(arena, ctx, rhs)
                || self.bounded_index(ctx, rhs) && self.nonnegative_int(arena, ctx, lhs),
            _ => self.bounded_index(ctx, id),
        }
    }

    pub(in super::super) fn integer_max(&self, ty: TyId) -> Option<u64> {
        let Ty::Int { bits, signed } = *self.types.get(ty) else { return None };
        Some(u64::MAX >> (64 - bits + u8::from(signed)))
    }

    fn known_number(&self, arena: &Arena, id: ExprId) -> Option<u64> {
        let n = match (arena.get_expr(id).0, self.expr_res.get(&id)) {
            (Expr::Char(c), _) => u64::from(*c),
            (Expr::Int(n), _) | (_, Some(ExprRes::Const(n) | ExprRes::TypeSize(n) | ExprRes::TypeAlign(n))) => *n,
            _ => return None,
        };
        (n <= self.integer_max(self.expr_ty[id.0 as usize])?).then_some(n)
    }

    // Bound the checked value at each operation's own width. A signed input
    // needs evidence that it is nonnegative before it can contribute a bound.
    fn result_bound(&self, arena: &Arena, id: ExprId, from: TyId) -> Option<u64> {
        let limit = self.integer_max(from)?;
        let signed = self.types.is_signed(from);
        let expr = arena.get_expr(id).0;
        if signed {
            let inner = match expr {
                Expr::Cast { inner, .. } => Some(*inner),
                Expr::Call { args, .. } if matches!(self.expr_res.get(&id), Some(ExprRes::Builtin(Builtin::Cast(t))) if *t == from) =>
                    args.first().map(|arg| arg.value),
                _ => None,
            };
            if let Some(inner) = inner {
                let ty = self.expr_ty[inner.0 as usize];
                if ty == NO_TY { return None; }
                if ty == self.types.bool_ { return Some(1); }
                let max = self.integer_max(ty)?;
                if !self.types.is_signed(ty) && max <= limit { return Some(max); }
                return self.result_bound(arena, inner, ty).filter(|&n| n <= limit);
            }
        }
        let Expr::Binary { op, lhs, rhs } = *expr else {
            return self.known_number(arena, id).or((!signed).then_some(limit));
        };
        let lt = self.expr_ty[lhs.0 as usize];
        let rt = self.expr_ty[rhs.0 as usize];
        if !self.types.is_int(lt) || !self.types.is_int(rt) { return None; }
        let number = |e| self.known_number(arena, e);
        let bound = match op {
            BinOp::And => [(lhs, lt), (rhs, rt)].into_iter()
                .filter_map(|(e, t)| number(e).or_else(|| self.result_bound(arena, e, t))).min()?,
            BinOp::Shr if !signed => limit >> (number(rhs)? & 63),
            BinOp::Shl if !signed && lt == from => {
                let k = number(rhs)? & 63;
                let a = self.result_bound(arena, lhs, lt)?;
                // Check before shifting so loss of high bits cannot shrink the bound.
                if a > limit >> k { return None; }
                a << k
            }
            BinOp::Div | BinOp::Rem if !signed && !self.types.is_signed(lt) => {
                let n = number(rhs)?;
                if op == BinOp::Rem { n.checked_sub(1)? }
                else { self.result_bound(arena, lhs, lt)?.checked_div(n)? }
            }
            BinOp::Or | BinOp::Xor | BinOp::Add => {
                let a = self.result_bound(arena, lhs, lt)?;
                let b = self.result_bound(arena, rhs, rt)?;
                // A smaller operand can set low bits absent from its upper bound.
                if op == BinOp::Add { a.checked_add(b)? }
                else { u64::MAX.checked_shr((a | b).leading_zeros()).unwrap_or(0) }
            }
            _ => return None,
        };
        (bound <= limit).then_some(bound)
    }

    pub(in super::super) fn fits_result(&self, arena: &Arena, id: ExprId, from: TyId, to: TyId) -> bool {
        if !matches!(arena.get_expr(id).0, Expr::Binary { .. }) { return false; }
        let Some(limit) = self.integer_max(to) else { return false };
        self.result_bound(arena, id, from).is_some_and(|n| n <= limit)
    }
}
