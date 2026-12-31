use super::*;

impl Walker<'_> {
    pub(super) fn test_value(&mut self, id: ExprId) -> Lowered {
        let mut value = self.lower(id, false, false, Read::Value);
        if value.truth.is_none() && !self.cfg.failed { value.truth = self.guard_constant(id); }
        value
    }

    // Use checked scalar values. The expression has already been lowered, including its effects.
    fn guard_constant(&self, mut id: ExprId) -> Option<bool> {
        let mut invert = false;
        while let Expr::Unary { op: super::UnOp::Not, inner } = *self.expr(id) {
            invert = !invert;
            id = inner;
        }
        let bool_ty = self.c.types.bool_;
        if self.c.ty_of(id) != bool_ty { return None; }
        if let Some(value) = self.guard_scalar(id, bool_ty) { return Some((value != 0) ^ invert); }
        let Expr::Binary { op, lhs, rhs } = *self.expr(id) else { return None };
        Some(self.guard_comparison(lhs, op, rhs, false)? ^ invert)
    }

    // Comparison lists may give adjacent literals different unsigned widths.
    pub(super) fn guard_comparison(&self, lhs: ExprId, op: BinOp, rhs: ExprId, narrow: bool) -> Option<bool> {
        if !op.is_cmp() { return None; }
        let left = self.c.ty_of(lhs);
        let right = self.c.ty_of(rhs);
        let types = &self.c.types;
        let (a, b) = if narrow && left != types.bool_ {
            let unsigned = |id, ty| {
                let Ty::Int { bits, signed: false } = *types.get(ty) else { return None };
                let n = self.guard_scalar(id, ty)?;
                (u64::BITS - n.leading_zeros() <= u32::from(bits)).then_some(n)
            };
            (unsigned(lhs, left)?, unsigned(rhs, right)?)
        } else {
            if left != right || !(left == types.bool_ || left == types.u64_) { return None; }
            (self.guard_scalar(lhs, left)?, self.guard_scalar(rhs, right)?)
        };
        Some(match op {
            BinOp::Eq => a == b, BinOp::Ne => a != b,
            BinOp::Lt => a < b, BinOp::Le => a <= b,
            BinOp::Gt => a > b, BinOp::Ge => a >= b,
            _ => return None,
        })
    }

    fn guard_scalar(&self, id: ExprId, ty: TyId) -> Option<u64> {
        let value = match (self.expr(id), self.c.expr_res.get(&id)) {
            (_, Some(ExprRes::Const(n))) => *n,
            (_, Some(ExprRes::TypeSize(n) | ExprRes::TypeAlign(n))) if ty == self.c.types.u64_ => *n,
            (Expr::Field { base, .. }, Some(ExprRes::SliceLen)) if ty == self.c.types.u64_ => {
                match (self.c.types.get(self.c.ty_of(*base)), self.expr(*base)) {
                    (Ty::Array { len, .. }, _) => *len,
                    (Ty::Str, Expr::Str(bytes)) => bytes.len() as u64,
                    _ => return None,
                }
            }
            (Expr::Bool(b), None) => u64::from(*b),
            (Expr::Int(n), None) if ty != self.c.types.bool_ => *n,
            _ => return None,
        };
        (ty != self.c.types.bool_ || value <= 1).then_some(value)
    }

    pub(super) fn scalar(&self, id: ExprId) -> u8 {
        (!matches!(self.c.expr_res.get(&id), Some(ExprRes::Fn(_) | ExprRes::FnVal(_)
            | ExprRes::MethodCall { .. } | ExprRes::Builtin(_) | ExprRes::ExternFn(_)
            | ExprRes::IfaceCall { .. } | ExprRes::Closure { .. }))
            && matches!(self.c.types.get(self.c.ty_of(id)), Ty::Bool | Ty::Int { .. } | Ty::Float { .. } | Ty::Str | Ty::Bytes)) as u8
    }

    // Check the selected slot instead of reading the entire record. Only an
    // increment or decrement needs the scalar result as an assignment input.
    pub(super) fn store_target(&mut self, id: ExprId, step: bool) -> (u32, u32) {
        if let Expr::Field { base, .. } = *self.expr(id)
            && let Some(p) = self.scalar_field(id, base, false)
        {
            self.cfg.expr_seen |= 1 << expr_kind(self.expr(id));
            let read = if step { self.temp() } else { SC_NO };
            self.expr_op(id, op(SC_COPY).sub(1).data(read, p, p));
            return (p, read);
        }
        let p = self.lvalue(id);
        (p, p)
    }

    // Read inline scalar storage without loading sibling fields of a copied record.
    pub(super) fn scalar_field(&mut self, id: ExprId, mut base: ExprId, value_read: bool) -> Option<u32> {
        if !matches!(self.c.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
            || !matches!(self.c.types.get(self.c.ty_of(id)), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
        { return None; }
        // A Boolean read may skip an owning local, but never an intermediate move field.
        let mut owning_read = self.cfg.cutover && value_read && self.c.ty_of(id) == self.c.types.bool_;
        let mut depth = self.depth;
        let owning = loop {
            let ty = self.c.ty_of(base);
            if depth >= 512 || !matches!(self.c.types.get(ty), Ty::Struct(_)) { return None; }
            match (self.expr(base), self.c.expr_res.get(&base)) {
                (Expr::Field { base: parent, .. }, Some(ExprRes::FieldAccess(..))) => {
                    owning_read = owning_read && !self.facts.moves(ty);
                    base = *parent;
                }
                (Expr::Ident(_), Some(ExprRes::Local(_))) => break self.facts.moves(ty),
                _ => return None,
            }
            depth += 1;
        };
        if owning && !owning_read { return None; }
        let p = self.place(id);
        if owning && (self.borrowed_payload(p) != 0 || saturated_path(solve::place_key(&self.cfg, p))) { return None; }
        if self.cfg.places.get(p as usize)?.root_kind != SC_ROOT_LOCAL { return None; }
        self.cfg.expr_seen |= 1 << expr_kind(self.expr(base));
        Some(p)
    }

    // A copied scalar ends its own inline owner. An indirect field still needs the storage.
    pub(super) fn finish_scalar_field(&mut self, id: ExprId) {
        let n = self.temp_drops.len();
        if !self.cfg.cutover || n <= self.temp_base || self.closed()
            || !matches!(self.c.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
            || !self.scalar_test(self.c.types.unwrap_opts(self.c.ty_of(id))) { return; }
        let mut root = id;
        while let Expr::Field { base, .. } = *self.expr(root)
            && matches!(self.c.expr_res.get(&root), Some(ExprRes::FieldAccess(..)))
            && matches!(self.c.types.get(self.c.ty_of(base)), Ty::Struct(_)) { root = base; }
        if self.temp_drops[n - 1].0 == root {
            self.pending_drops(self.span(id), SC_NO, n - 1);
            self.temp_drops.pop();
        }
    }

    pub(super) fn local_take(&self, place: u32) -> u8 {
        let Some(p) = self.cfg.places.get(place as usize) else { return 0 };
        // Lookup by binding identity because replacements can change the place generation.
        if p.root_kind == SC_ROOT_LOCAL && self.locals.iter().rev().any(|l|
            l.managed && self.cfg.places.get(l.place as usize).is_some_and(|v| v.root == p.root)) {
            SC_TAKE_MANAGED
        } else { self.borrowed_payload(place) }
    }

    // The owner behind (&items[i]).field belongs to the backing storage. Only
    // use that root for receivers. Stores must keep the address as their base.
    pub(in crate::check::scfg) fn receiver_place(&mut self, id: ExprId) -> u32 {
        if let Some(ExprRes::FieldAccess(_, field)) = self.c.expr_res.get(&id)
            && let Expr::Field { base: ptr, .. } = *self.expr(id)
            && let Expr::AddrOf(record) = *self.expr(ptr)
            && let Expr::Index { base, .. } = *self.expr(record)
            && self.facts.owns(self.c.ty_of(id)) && self.external_elements(base)
        {
            let p = self.place(record);
            return self.project(p, SC_PROJ_FIELD, *field as u32, id);
        }
        self.place(id)
    }

    fn external_elements(&self, base: ExprId) -> bool {
        let ty = self.c.ty_of(base);
        match self.c.expr_res.get(&base) {
            Some(ExprRes::Local(name)) => matches!(self.c.types.get(ty), Ty::Slice { .. })
                && self.params().iter().any(|p| p.0 == *name)
                && !self.bindings.iter().any(|(n, _)| *n == name),
            Some(ExprRes::SelfField(..)) => self.c.vec_buf_elem(ty).is_some_and(|(_, ptr, _)| !ptr),
            _ => false,
        }
    }
}

pub(super) fn match_arm_truth(binding: &ArmBinding<'_>, value: Option<bool>) -> Option<bool> {
    let (ArmBinding::Match(pat, _), Some(value)) = (binding, value) else { return None };
    bool_pattern(pat, value)
}

fn bool_pattern(pat: &Pattern, value: bool) -> Option<bool> {
    match pat {
        Pattern::Bool(want) => Some(*want == value),
        Pattern::Wild => Some(true),
        Pattern::Or(parts) => {
            let mut found = Some(false);
            for part in parts {
                match bool_pattern(part, value) {
                    Some(true) => return Some(true),
                    Some(false) => {},
                    None => found = None,
                }
            }
            found
        }
        // A named or numeric pattern needs its own value resolution.
        _ => None,
    }
}
