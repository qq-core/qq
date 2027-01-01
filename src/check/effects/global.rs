//! Resolve cleanup on scalar copies after typing a global initializer.
use crate::check::{collect::Checker, fx::FnCtx, *};
use crate::ast::visit::Visit;

pub(in crate::check) struct Call { global: usize, callee: FnId, ignored: Effects }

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
        let trusted = std::mem::replace(&mut self.ctx.in_trust, true);
        self.branch(body, None);
        self.ctx.in_trust = trusted;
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
    pub(in crate::check) fn reset_global_calls(&mut self, global: usize) {
        // A retried or framed initializer replaces the current observations.
        while self.global_effect_calls.last().is_some_and(|call| call.global == global) {
            self.global_effect_calls.pop();
        }
    }

    pub(super) fn observe_global_call(&mut self, global: usize, callee: FnId, known: Effects, trusted: bool) {
        let ignored = if trusted { known.union(Effects::MEM) } else { known };
        self.global_effect_calls.push(Call { global, callee, ignored });
    }

    pub(super) fn report_late_global_effects(&mut self) {
        if self.diags.has_errors() || self.global_effect_calls.is_empty() { return; }
        let mut added = Vec::new();
        for call in &self.global_effect_calls {
            let effects = self.fns[call.callee.0 as usize].effective_effects().diff(call.ignored);
            if effects.is_empty() { continue; }
            if added.is_empty() { added.resize(self.globals.len(), Effects::EMPTY); }
            added[call.global] = added[call.global].union(effects);
        }
        for (global, effects) in added.into_iter().enumerate() {
            if !effects.is_empty() { self.emit_global_init_effects(global, effects, false); }
        }
    }

    fn emit_global_init_effects(&mut self, gi: usize, effects: Effects, called_extern: bool) {
        let sp = self.globals[gi].span;
        let bad = Effects(effects.0 & Effects::ENFORCED.0);
        if !bad.is_empty() {
            let msg = Self::global_init_effect_message(&self.globals[gi].name, &bad.format());
            self.diags.error("E105", sp, msg);
            self.diags.items.last_mut().unwrap().origin = Some(crate::span::EffectOrigin {
                span: sp, reason: String::new(), chain: vec![format!("#glob:{gi}:{}", bad.0)],
            });
        }
        if self.freestanding && (called_extern || (effects.0 & super::super::safety_util::FS_FORBID.0) != 0) {
            let msg = format!("global '{}' initializer is disallowed in --freestanding mode", self.globals[gi].name);
            self.diags.error("E135", sp, msg);
        }
    }

    pub(in crate::check) fn global_init_effects(&mut self, arena: &Arena, ctx: &mut FnCtx, gi: usize, init: ExprId) {
        ctx.effect_global = Some(gi);
        Reads { arena, ck: self, ctx, locals: Vec::new() }.expr(init);
        ctx.effect_global = None;
        self.emit_global_init_effects(gi, ctx.used_effects, ctx.called_extern);
    }

    pub(in crate::check) fn global_init_effect_message(name: &str, effects: &str) -> String {
        format!("global '{name}' initializer performs disallowed effect(s): {effects}. \
                 Initialize the value in a function with the required effects, then pass it where needed")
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
        if !self.fresh_global_record(arena, source, ty) { return; }
        let span = arena.get_expr(root).1;
        if let Some(method) = self.lookup_close_fn(arena, ty, span, true) {
            self.apply_close(ctx, method, span, false);
            self.drops.implicit.temps.insert(root, (method, crate::check::implicit::Temp::Pending));
        }
    }

    // Check declared field types. A pointer load or an opaque handle does
    // not establish that the returned record owns its backing storage.
    fn fresh_global_record(&self, arena: &Arena, source: ExprId, ty: TyId) -> bool {
        // Only descend into literal fields. Their syntax bounds the walk.
        let mut pending = Vec::new();
        let mut next = Some((source, ty));
        while let Some((source, ty)) = next {
            let Expr::StructLit { fields, .. } = arena.get_expr(source).0 else { return false };
            let Ty::Struct(sid) = *self.types.get(ty) else { return false };
            let record = &self.types.structs[sid.0 as usize];
            next = None;
            for (i, f) in fields.iter().enumerate() {
                let Some(slot) = f.name.as_deref().map_or(Some(i), |n| record.field_index(n)) else { return false };
                let Some(field) = record.fields.get(slot) else { return false };
                if self.independent_scalar(field.ty) && !crate::check::fstr::may_exit(arena, f.value) { continue; }
                if matches!(arena.get_expr(f.value).0, Expr::Str(_) | Expr::None) { continue; }
                if let Some(other) = next.replace((f.value, field.ty)) { pending.push(other); }
            }
            if next.is_none() { next = pending.pop(); }
        }
        true
    }
}
