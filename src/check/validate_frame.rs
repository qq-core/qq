//! Frame storage for explicit locals and scoped cleanups.
use super::{collect::Checker, fx::{FxSet, NO_TY}, validate::ValidationCtx, *};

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
        let scoped = self.slice_read_root(arena, base);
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
        let target = if let Some((id, callee, pi)) = call {
            match self.expr_res.get(&id) {
                Some(&ExprRes::Fn(f) | &ExprRes::MethodCall { func: f, .. }) => {
                    if !vc.facts.constants.slot_readonly(f, pi + 1) || self.raw_view_escape(f) { return; }
                }
                Some(ExprRes::Builtin(b)) if Self::is_str_builtin_arg(*b, pi) => {}
                _ => return,
            }
            self.view_param_type(source, callee, self.expr_res.get(&id), pi)
        } else { self.types.str_ };
        if self.fresh_owner_view(arena, (source, owner), target, false, vc.facts) {
            self.arm_projection(arena, frame, owner, false, None);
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
