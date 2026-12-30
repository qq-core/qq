//! Frame storage for explicit locals and scoped cleanups.
use super::{collect::Checker, drop_projection::compare::ComparisonFacts, fx::{FxSet, NO_TY},
    validate::ValidationCtx, validate_facts::ValidationFacts, *};

pub(super) enum FrameSource<'a> { Ordinary, Cutover(&'a [TyId]) }

#[derive(Default)]
pub(super) struct ScopedFrame {
    pub producers: FxSet<ExprId>,
    pub slots: Vec<TyId>,
}

impl Checker<'_> {
    // The selected local moves into the result slot. Leave other arm locals
    // and outer bindings on their original cleanup paths.
    fn transfer_projection(&mut self, arena: &Arena, stmt: &Stmt) {
        let mut tail = |body: &[StmtId]| {
            if let Some((id, index)) = self.branch_owner(arena, body) {
                let plan = &mut self.drops.implicit;
                plan.owners[index].flag = true;
                plan.record(id, index, false);
            } else if let Some(&sid) = body.last() {
                self.transfer_projection(arena, arena.get_stmt(sid).0);
            }
        };
        let expr = if let Stmt::Expr(id) = stmt { Some(arena.get_expr(*id).0) } else { None };
        match (stmt, expr) {
            (Stmt::If { then_body, elifs, else_body, .. }, _)
            | (_, Some(Expr::IfExpr { then_body, elifs, else_body, .. })) => {
                tail(then_body);
                for (_, _, body) in elifs { tail(body); }
                tail(else_body);
            }
            (Stmt::Match { arms, .. }, _) | (_, Some(Expr::MatchExpr { arms, .. })) => {
                for arm in arms { tail(&arm.body); }
            }
            (Stmt::Trust { body, .. }, _) => tail(body),
            (_, Some(Expr::Catch { arms, inner, .. })) => {
                for arm in arms { tail(&arm.body); }
                self.transfer_projection(arena, &Stmt::Expr(*inner));
            }
            (_, Some(Expr::Try(inner) | Expr::Cast { inner, .. })) => self.transfer_projection(arena, &Stmt::Expr(*inner)),
            _ => {}
        }
    }

    // Only a checked consumer turns a reachable lifetime end into a MIR cleanup.
    // A regular read can use its own value slot. A scoped view needs hidden storage.
    pub(super) fn arm_projection(&mut self, arena: &Arena, frame: &mut ScopedFrame, owner: ExprId, scoped: bool, left: Option<ExprId>) {
        if !frame.producers.remove(&owner) { return; }
        let ty = self.expr_ty[owner.0 as usize];
        let Some(method) = self.drops.call(ty) else { return };
        self.transfer_projection(arena, &Stmt::Expr(owner));
        self.drops.implicit.temps.insert(owner, (method, implicit::Temp::Pending));
        if scoped { frame.slots.push(ty); }
        if let Some(id) = left { frame.slots.push(self.expr_ty[id.0 as usize]); }
    }

    pub(super) fn projection_read(&mut self, arena: &Arena, id: ExprId, vc: &mut ValidationCtx<'_>) {
        let Some(frame) = vc.scoped.as_deref_mut() else { return };
        if vc.dead || frame.producers.is_empty() { return; }
        let base = match *arena.get_expr(id).0 {
            // The caller only passes a slice when its value is discarded.
            Expr::Slice { .. } => id,
            Expr::Field { base, .. } if matches!(self.expr_res.get(&id), Some(ExprRes::SliceLen)) => base,
            Expr::Field { .. } if matches!(self.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
                && self.independent_scalar(self.expr_ty[id.0 as usize]) => self.field_root(arena, id),
            Expr::Index { base, .. } if self.independent_scalar(self.expr_ty[id.0 as usize]) => self.field_root(arena, base),
            _ => return,
        };
        let scoped = self.scoped_read_root(arena, id, self.field_root(arena, base));
        let owner = scoped.unwrap_or(base);
        if !frame.producers.contains(&owner) { return; }
        let storage = self.vec_buf_elem(self.expr_ty[owner.0 as usize]).is_some();
        if self.fresh_base(arena, owner, storage, vc.facts) {
            self.arm_projection(arena, frame, owner, scoped.is_some(), None);
        }
    }

    pub(super) fn projection_argument(&mut self, arena: &Arena, arg: ExprId, vc: &mut ValidationCtx<'_>, call: Option<(ExprId, ExprId, usize)>) {
        let Some(frame) = vc.scoped.as_deref_mut() else { return };
        if vc.dead || frame.producers.is_empty() { return; }
        // The byte getter borrows from its receiver without a coercion.
        if call.is_none()
            && let Some((owner, true)) = self.argument_view_receiver(arena, arg, vc.facts)
            && frame.producers.contains(&owner)
        {
            self.arm_projection(arena, frame, owner, false, None);
            return;
        }
        let (source, owner) = self.view_parts(arena, arg);
        if !frame.producers.contains(&owner) { return; }
        let Some(target) = self.readonly_view_target(source, call, vc.facts) else { return };
        if self.fresh_owner_view(arena, (source, owner), target, false, vc.facts) {
            self.arm_projection(arena, frame, owner, false, None);
        }
    }

    fn proven_owner(&self, arena: &Arena, vc: &mut ValidationCtx<'_>, id: ExprId) {
        if let Some(owner) = self.temporary_owner(arena, id, vc.facts) { vc.seen_projections.insert(owner); }
    }

    // Warn at the producer once. An already checked outer consumer can
    // account for several nested projections of the same owner.
    pub(super) fn warn_read(&mut self, arena: &Arena, id: ExprId, vc: &mut ValidationCtx<'_>) {
        let expr = arena.get_expr(id).0;
        let base = match *expr {
            Expr::Field { base, .. } if matches!(self.expr_res.get(&id), Some(ExprRes::FieldAccess(..) | ExprRes::SliceLen)) => base,
            Expr::Index { base, .. } | Expr::Slice { base, .. } => base,
            _ => return,
        };
        let root = self.field_root(arena, base);
        let length = matches!(self.expr_res.get(&id), Some(ExprRes::SliceLen));
        let scoped = self.scoped_read_root(arena, id, root);
        if length && scoped.is_none() && self.is_ty(base, |t| matches!(t, Ty::Array { .. })) {
            self.projection_values(arena, &Stmt::Expr(root), &mut |this, tail| {
                if this.fresh_result(arena, tail, false, true, vc.facts, &|_| false) { this.proven_owner(arena, vc, tail); }
            });
        } else if length || self.independent_scalar(self.expr_ty[id.0 as usize]) {
            let owner = scoped.unwrap_or(root);
            let storage = self.vec_buf_elem(self.expr_ty[owner.0 as usize]).is_some();
            if self.fresh_base(arena, owner, storage, vc.facts) { self.proven_owner(arena, vc, owner); }
        }
        self.warn_projection_once(arena, &mut vc.seen_projections, vc.facts, root);
    }

    pub(super) fn warn_receiver(&mut self, arena: &Arena, vc: &mut ValidationCtx<'_>, func: Option<FnId>, recv: ExprId) {
        let root = self.field_root(arena, recv);
        if let Some(func) = func
            && self.independent_result(&self.fns[func.0 as usize]) && !vc.facts.receiver_closes_or_stores_global(func) {
            if let Some(owner) = self.indexed_array_root(arena, root) {
                if self.fresh_base(arena, owner, false, vc.facts) { self.proven_owner(arena, vc, owner); }
            } else if self.computed_owner(arena, root) {
                self.proven_owner(arena, vc, root);
            }
        }
        self.warn_projection_once(arena, &mut vc.seen_projections, vc.facts, root);
    }

    pub(super) fn warn_deref(&mut self, arena: &Arena, vc: &mut ValidationCtx<'_>, id: ExprId, compound: bool) {
        let Expr::Deref(ptr) = *arena.get_expr(id).0 else { return };
        let Some(&ExprRes::MethodCall { func, recv }) = self.expr_res.get(&ptr) else { return };
        let f = &self.fns[func.0 as usize];
        let Some(sid) = f.recv else { return };
        if compound {
            self.warn_projection_once(arena, &mut vc.seen_projections, vc.facts, recv);
        } else if !f.fallible && f.params.is_empty() && self.independent_scalar(self.expr_ty[id.0 as usize])
            && !vc.facts.receiver_closes_or_stores_global(func) && vc.facts.constants.function(func).returns & 1 != 0
            && (self.par_deref_owner(recv, f, sid) || self.fresh_base(arena, recv, false, vc.facts)) {
            self.proven_owner(arena, vc, recv);
        }
    }

    fn readonly_view_target(&mut self, source: ExprId, call: Option<(ExprId, ExprId, usize)>, facts: &ValidationFacts) -> Option<TyId> {
        let Some((id, callee, pi)) = call else { return Some(self.types.str_) };
        match self.expr_res.get(&id) {
            Some(&ExprRes::Fn(f) | &ExprRes::MethodCall { func: f, .. }) => {
                if !facts.constants.slot_readonly(f, pi + 1) || self.raw_view_escape(f) { return None; }
            }
            Some(ExprRes::EnumConstruct(..)) => {}
            Some(ExprRes::Builtin(b)) if Self::is_str_builtin_arg(*b, pi) => {}
            _ => return None,
        }
        Some(self.view_param_type(source, callee, self.expr_res.get(&id), pi))
    }

    pub(super) fn warn_argument(&mut self, arena: &Arena, vc: &mut ValidationCtx<'_>, arg: ExprId, call: Option<(ExprId, ExprId, usize)>) {
        let call = call.filter(|(id, _, _)| !matches!(self.expr_res.get(id), Some(ExprRes::PushFStr { .. })));
        let (source, owner) = self.view_parts(arena, arg);
        let Some(target) = self.readonly_view_target(source, call, vc.facts) else { return };
        if let Some((recv, true)) = self.argument_view_receiver(arena, arg, vc.facts) {
            self.proven_owner(arena, vc, recv);
        } else if self.fresh_owner_view(arena, (source, owner), target, false, vc.facts) {
            self.proven_owner(arena, vc, owner);
        } else if self.owner_view(source, target) {
            self.warn_projection_once(arena, &mut vc.seen_projections, vc.facts, owner);
        }
    }

    pub(super) fn validate_frame(&mut self, fid: FnId, locals: u64, source: FrameSource<'_>) {
        let slots = match source {
            FrameSource::Ordinary => self.drops.implicit.frame_slots.get(&fid).map_or(&[][..], Vec::as_slice),
            FrameSource::Cutover(slots) => slots,
        };
        let total = slots.iter().filter(|&&ty| ty != NO_TY && ty != self.types.error)
            .fold(locals, |size, &ty| size.saturating_add(self.types.layout(ty).size));
        if total > MAX_TYPE_BYTES {
            let f = &self.fns[fid.0 as usize];
            self.diags.error("E117", f.span, format!("function '{}' local stack size exceeds 1 GiB", f.display_name(&self.types)));
        }
    }
}
