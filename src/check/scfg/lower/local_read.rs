use super::*;

impl Walker<'_> {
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
            && let Some(p) = self.scalar_field(id, base)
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
    pub(super) fn scalar_field(&mut self, id: ExprId, mut base: ExprId) -> Option<u32> {
        if !matches!(self.c.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
            || !matches!(self.c.types.get(self.c.ty_of(id)), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
        { return None; }
        let mut depth = self.depth;
        loop {
            let ty = self.c.ty_of(base);
            if depth >= 512 || !matches!(self.c.types.get(ty), Ty::Struct(_)) { return None; }
            match (self.expr(base), self.c.expr_res.get(&base)) {
                (Expr::Field { base: parent, .. }, Some(ExprRes::FieldAccess(..))) => base = *parent,
                (Expr::Ident(_), Some(ExprRes::Local(_))) if !self.facts.moves(ty) => break,
                _ => return None,
            }
            depth += 1;
        }
        let p = self.place(id);
        if self.cfg.places.get(p as usize)?.root_kind != SC_ROOT_LOCAL { return None; }
        self.cfg.expr_seen |= 1 << expr_kind(self.expr(base));
        Some(p)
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
