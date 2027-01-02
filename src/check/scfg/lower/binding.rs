//! Lower assignment targets, stores and local declarations.
use super::*;

impl<'a> Walker<'a> {
    pub(super) fn lvalue(&mut self, id: ExprId) -> u32 {
        let mut evaluated = SC_NO;
        match *self.expr(id) {
            // A direct store checks the pointer loan without reading the previous pointee.
            Expr::Deref(base) if matches!(self.expr(base), Expr::Ident(_)) => {
                let src = self.place(base);
                self.expr_op(base, op(SC_COPY).sub(SC_COPY_ADDRESS).data(SC_NO, src, SC_NO));
            }
            Expr::Field { base, .. } | Expr::Deref(base) => { evaluated = self.expr_value(base); }
            Expr::Index { base, idx, .. } => {
                self.cfg.expr_seen |= 1 << expr_kind(self.expr(id));
                evaluated = self.expr_value(base);
                let index = self.expr_value(idx);
                self.expr_op(id, op(SC_COPY).sub(self.scalar(id)).data(SC_NO, evaluated, index));
            }
            _ => {}
        }
        let place = self.place(id);
        if self.cfg.places.get(place as usize).is_some_and(|p| p.root_kind == SC_ROOT_TEMP && p.projection_len > 0) {
            return self.address_place(id, evaluated, 0);
        }
        place
    }

    fn check_send(&mut self, sid: StmtId, dst: u32, ty: TyId) {
        if self.facts.send(ty) { self.stmt_op(sid, op(SC_CHECK_SEND).sub(2).data(SC_NO, dst, SC_NO).aux(ty.0)); }
    }

    pub(super) fn assign(&mut self, sid: StmtId, lhs: ExprId, rhs: ExprId, mode: AssignOp) -> u32 {
        let before = self.bindings.len();
        let (dst, _) = self.store_target(lhs, false);
        let fresh = self.bindings.len() != before;
        let base = self.temp_base;
        let join = (mode == AssignOp::QQ).then(|| self.coalesce_branch(sid, dst));
        let mode = if join.is_some() { AssignOp::Set } else { mode };
        let ty = self.c.ty_of(lhs);
        let view = self.view_target(rhs, ty);
        let moved = !view && mode == AssignOp::Set && self.facts.moves(self.c.ty_of(rhs));
        let discard = matches!(self.expr(lhs), Expr::Ident(name) if name == "_");
        let val = self.result_input(rhs, moved, false, discard.then_some(ViewUse::Discard));
        let p = if view { self.bind_temp(rhs, val) } else if moved { self.source_place(rhs, val) } else { val };
        let d = self.next_generation(dst, p, moved);
        // A first assignment binds an inferred local for the lifetime of this scope.
        if moved && fresh && matches!(self.expr(lhs), Expr::Ident(_)) {
            self.locals.push(Local { place: d, ty: self.c.ty_of(rhs), stmt: sid, managed: false });
        }
        let mut store = if moved { op(SC_MOVE) } else { op(SC_ASSIGN).sub(op_code(mode)) }.data(d, p, d);
        if view {
            // Materialize the loan before the store so projected destinations use the usual transfer.
            let borrowed = self.temp();
            self.expr_op(rhs, op(SC_BORROW).data(borrowed, val, p).flag(true));
            store.src = borrowed;
            store.flags = SC_VIEW_STORE;
            store.aux = ty.0;
        }
        if moved && join.is_none() && (discard || !fresh) {
            store.target = if !discard && self.facts.owns(ty) { ty } else { self.c.ty_of(rhs) }.0;
        }
        self.stmt_op(sid, store);
        self.check_send(sid, d, ty);
        let keep = if moved { val } else { SC_NO };
        if let Some(done) = join { self.coalesce_join(sid, done, base, keep); return SC_NO; }
        keep
    }

    pub(super) fn declare(&mut self, sid: StmtId, name: &'a str, value: Option<ExprId>, managed: bool) -> u32 {
        let ty = self.var_ty(sid);
        // A use binding snapshots a pointer. Only the selected owner is closed on exit.
        let moved = self.facts.moves(ty);
        let val = value.map_or(SC_NO, |e| self.input(e, moved));
        let mut p = self.bind(name);
        // A declaration without an initializer can acquire an owner later.
        self.locals.push(Local { place: p, ty, stmt: sid, managed });
        let mut keep = SC_NO;
        if let Some(v) = value {
            if !managed && self.view_target(v, ty) {
                let source = self.bind_temp(v, val);
                p = self.next_generation(p, source, false);
                self.stmt_op(sid, op(SC_BORROW).data(p, val, source).flag(true));
            } else {
                let source = if moved { self.source_place(v, val) } else { val };
                p = self.next_generation(p, source, moved);
                if moved { keep = val; }
                self.stmt_op(sid, control::binding(p, source, moved));
            }
        } else {
            self.empty_binding(sid, ty, p);
        }
        self.check_send(sid, p, ty);
        keep
    }
}
