//! Resolve cleanup on scalar copies after typing a global initializer.
use crate::check::{collect::Checker, fx::FnCtx, *};
use crate::ast::visit::Visit;

struct Reads<'a, 'b, 'c> {
    arena: &'a Arena,
    ck: &'b mut Checker<'c>,
    ctx: &'b mut FnCtx,
    locals: Vec<&'a str>,
}

impl<'a> Visit<'a> for Reads<'a, '_, '_> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}

    fn trust(&mut self, body: &[StmtId]) {
        let before = self.ctx.used_effects;
        self.branch(body, None);
        self.ctx.used_effects = before.union(self.ctx.used_effects.diff(Effects::MEM));
    }

    fn expr(&mut self, id: ExprId) {
        let expr = self.arena.get_expr(id).0;
        match expr {
            Expr::Lambda { .. } => return,
            Expr::AddrOf(place) => {
                // Taking a field's address skips the scalar copy. Computing the place still evaluates its indices.
                if let Expr::Field { base, .. } = self.arena.get_expr(*place).0 { return self.expr(*base); }
            }
            Expr::Field { base, .. } if matches!(self.ck.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
                && self.ck.independent_scalar(self.ck.expr_ty[id.0 as usize]) => {
                self.ck.global_projection(self.arena, self.ctx, *base);
            }
            _ => {}
        }
        self.children(expr);
    }
}

impl Checker<'_> {
    pub(in crate::check) fn global_projections(&mut self, arena: &Arena, ctx: &mut FnCtx, init: ExprId) {
        Reads { arena, ck: self, ctx, locals: Vec::new() }.expr(init);
    }

    // Initializers have no caller to own a drop edge. Charge the close to
    // the initializer and let ordinary field lowering copy before cleanup.
    fn global_projection(&mut self, arena: &Arena, ctx: &mut FnCtx, base: ExprId) {
        let root = self.field_root(arena, base);
        let ty = self.expr_ty[root.0 as usize];
        if !self.is_ty(root, |t| matches!(t, Ty::Struct(_))) { return; }
        let source = match arena.get_expr(root).0 {
            Expr::StructLit { .. } => root,
            Expr::Call { .. } if Self::simple_call(arena, root) => {
                let Some(value) = self.free_call(root).and_then(|f| self.getter_result(arena, f)) else { return };
                value
            }
            _ => return,
        };
        if !self.fresh_global_record(arena, source, ty, 0) { return; }
        let span = arena.get_expr(root).1;
        if let Some(method) = self.lookup_close_fn(arena, ty, span, true) {
            self.apply_close(ctx, method, span, false);
            self.drops.implicit.temps.insert(root, (method, crate::check::implicit::Temp::Pending));
        }
    }

    // Factory bodies have not been checked yet. Inspect declared field types,
    // never infer freshness from a pointer load or an opaque returned handle.
    fn fresh_global_record(&self, arena: &Arena, source: ExprId, ty: TyId, depth: u8) -> bool {
        let Expr::StructLit { fields, .. } = arena.get_expr(source).0 else { return false };
        let Ty::Struct(sid) = *self.types.get(ty) else { return false };
        let record = &self.types.structs[sid.0 as usize];
        depth < 8 && fields.iter().enumerate().all(|(i, f)| {
            let Some(slot) = f.name.as_deref().map_or(Some(i), |n| record.field_index(n)) else { return false };
            let Some(field) = record.fields.get(slot) else { return false };
            self.independent_scalar(field.ty) && !crate::check::fstr::may_exit(arena, f.value)
                || matches!(arena.get_expr(f.value).0, Expr::Str(_) | Expr::None)
                || self.fresh_global_record(arena, f.value, field.ty, depth + 1)
        })
    }
}
