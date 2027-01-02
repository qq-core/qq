//! Initialization, const storage and local-frame checks independent of borrow analysis.
use super::{collect::Checker, fx::NO_TY, safety_util::{indirect_target, target_first},
    validate_const::ConstCtx, validate_facts::ValidationFacts, validate_frame::ScopedFrame, *};

pub(super) const RETURN: u8 = 1;
const BREAK: u8 = 2;
const CONTINUE: u8 = 4;

pub(super) struct ValidationCtx<'a> {
    pub policy: ConstCtx,
    pub facts: &'a ValidationFacts,
    pub ret: TyId,
    pub frame: u64,
    pub scoped: Option<&'a mut ScopedFrame>,
    pub seen_projections: fx::FxSet<ExprId>,
    pub dead: bool,
    pub(super) frame_only: bool,
    loop_tail: bool,
    pub exits: u8,
}

impl<'a> ValidationCtx<'a> {
    fn new(facts: &'a ValidationFacts, ret: TyId, scoped: Option<&'a mut ScopedFrame>) -> Self {
        Self {
            policy: ConstCtx::default(), facts, ret, frame: 0, scoped, dead: false,
            seen_projections: fx::FxSet::default(), exits: 0, frame_only: false, loop_tail: false,
        }
    }
}

impl Checker<'_> {
    pub(super) fn validate_globals(&mut self, arena: &Arena, facts: &ValidationFacts) {
        for gi in 0..self.globals.len() {
            let g = &self.globals[gi];
            let (ty, init, span, module, name) = (g.ty, g.init, g.span, g.module, g.name.clone());
            if init.is_none() {
                if self.requires_value(ty, true) { self.emit_nonnull(span, "global", &name, ty); }
                else if self.ty_has_no_empty(module, ty, &mut Vec::new()) {
                    self.diags.error("E105", span, format!(
                        "global '{name}' of type '{}' needs an initialized resource handle. Create the value in a function and pass it where needed",
                        self.types.display(ty)));
                }
            }
            if let Some(id) = init {
                let mut vc = ValidationCtx::new(facts, self.types.void, None);
                vc.policy.global = Some(gi);
                self.validation_expr(arena, id, &mut vc, None);
            }
        }
        // Extern declarations have no body. Check their contracts once alongside initializers.
        for ei in 0..self.externs.len() {
            let ex = &self.externs[ei];
            if ex.reqs.is_empty() && ex.ens.is_empty() { continue; }
            let mut vc = ValidationCtx::new(facts, ex.ret, None);
            vc.policy.fn_has_mem = ex.effects.0 & Effects::MEM.0 != 0;
            for (name, _) in &ex.params { vc.policy.bind(name, false); }
            self.validation_conditions(arena, &mut vc, false, |c| &c.externs[ei].reqs);
            self.validation_conditions(arena, &mut vc, true, |c| &c.externs[ei].ens);
        }
    }

    fn validation_conditions(&mut self, arena: &Arena, vc: &mut ValidationCtx<'_>, post: bool,
                             ids: impl Fn(&Self) -> &[ExprId]) {
        let count = ids(self).len();
        if count == 0 { return; }
        let mark = vc.policy.locals.len();
        if post && vc.ret != self.types.void { vc.policy.bind("ret", false); }
        // Clauses share the function's storage budget, but each has its own control flow.
        let exits = std::mem::take(&mut vc.exits);
        for i in 0..count {
            self.validation_expr(arena, ids(self)[i], vc, None);
            vc.exits = 0;
        }
        vc.exits = exits;
        vc.policy.locals.truncate(mark);
    }

    pub(super) fn validate_body(&mut self, arena: &Arena, bi: usize, body: &[StmtId], facts: &ValidationFacts,
                                scoped: Option<&mut ScopedFrame>) -> u64 {
        let fid = self.fn_bodies[bi].0;
        if self.erased.generated.contains(&fid) || self.drops.helpers.contains_key(&fid) { return 0; }
        let f = &self.fns[fid.0 as usize];
        // Entry creates the default inside the method, even for an indirect call.
        if let Some(ty) = self.map_entry_val(fid) && self.requires_value(ty, false) {
            let at = self.fn_inst_span.get(&fid).copied().unwrap_or(f.span);
            self.diags.error("E133", at, format!(
                "Map.entry cannot zero-initialize '{}'. An empty enum has no default variant. Use Map.get_or_put or Map.set with a value.",
                self.types.display(ty)));
        }
        let mut vc = ValidationCtx::new(facts, f.ret, scoped);
        vc.policy.caller = Some(fid);
        vc.policy.fn_has_mem = (if f.is_test { f.inferred_effects } else { f.declared_effects }).0 & Effects::MEM.0 != 0;
        if f.recv.is_some() || f.recv_enum.is_some() { vc.policy.bind("self", false); }
        for (name, _, _) in &f.params { vc.policy.bind(name, false); }
        loop {
            self.validation_conditions(arena, &mut vc, false, |c| &c.fn_bodies[bi].2);
            let target = (!vc.frame_only && vc.ret != self.types.void).then_some(vc.ret);
            self.validation_block(arena, body, &mut vc, target);
            self.validation_conditions(arena, &mut vc, true, |c| &c.fn_bodies[bi].3);
            // Lowering emits the false edge even for a literal true condition. Count
            // its storage without diagnosing dead code or running its cleanups twice.
            if !vc.loop_tail || vc.frame_only { return vc.frame; }
            vc.policy.skip_checks = true;
            vc.frame_only = true;
            vc.frame = 0;
            vc.exits = 0;
        }
    }

    fn validation_slot(&self, vc: &mut ValidationCtx<'_>, ty: TyId) {
        if ty != NO_TY && ty != self.types.error { vc.frame = vc.frame.saturating_add(self.types.layout(ty).size.max(1)); }
    }

    pub(super) fn emit_nonnull(&mut self, span: Span, kind: &str, name: &str, ty: TyId) {
        let t = self.types.display(ty);
        let msg = if self.requires_value(ty, false) {
            format!("uninitialized {kind} '{name}' of type '{t}' requires an explicit value")
        } else {
            format!("uninitialized {kind} '{name}' contains non-null pointer, interface, or fn pointer '{t}'")
        };
        self.diags.error("E133", span, msg);
    }

    pub(super) fn validation_struct(&mut self, id: ExprId, fields: &[LitField], span: Span, nonnull: bool) {
        let ty = self.expr_ty[id.0 as usize];
        if !self.requires_value(ty, nonnull) { return; }
        let Ty::Struct(sid) = *self.types.get(ty) else { return };
        let si = &self.types.structs[sid.0 as usize];
        let mut init = vec![false; si.fields.len()];
        for (i, field) in fields.iter().enumerate() {
            let k = if let Some(name) = &field.name { si.field_index(name) } else { Some(i) };
            if let Some(slot) = k.and_then(|k| init.get_mut(k)) { *slot = true; }
        }
        for (field, initialized) in si.fields.iter().zip(init) {
            if !initialized && self.requires_value(field.ty, nonnull) {
                let kind = if self.requires_value(field.ty, false) { "required" } else { "non-null" };
                self.diags.error("E133", span, format!("struct literal '{}' omits {kind} field '{}'", self.types.display(ty), field.name));
            }
        }
    }

    fn validation_cond_readonly(&self, arena: &Arena, cond: ExprId, vc: &ValidationCtx<'_>) -> bool {
        let ty = self.expr_ty[cond.0 as usize];
        if ty == NO_TY || !self.types.unwrap_opt(ty).is_some_and(|t| vc.facts.is_move(t)) { return false; }
        match *arena.get_expr(cond).0 {
            Expr::Deref(base) | Expr::Field { base, .. } => self.is_ty(base, |t| matches!(t, Ty::Ptr { is_const: true, .. })),
            _ => false,
        }
    }

    fn validation_branch(&mut self, arena: &Arena, body: &[StmtId], bind: Option<(&str, bool)>, vc: &mut ValidationCtx<'_>, target: Option<TyId>) -> bool {
        let mark = vc.policy.locals.len();
        if let Some((name, readonly)) = bind { vc.policy.bind(name, readonly); }
        let live = self.validation_block(arena, body, vc, target);
        vc.policy.locals.truncate(mark);
        live
    }

    pub(super) fn validation_choices(&mut self, arena: &Arena, parts: &super::stmt::IfParts<'_>, vc: &mut ValidationCtx<'_>, target: Option<TyId>) -> bool {
        let dead = vc.dead;
        let readonly = parts.cond_bind.is_some() && self.validation_cond_readonly(arena, parts.cond, vc);
        let condition_live = self.validation_expr(arena, parts.cond, vc, (parts.cond_bind.is_some() && !readonly).then_some(NO_TY));
        vc.dead |= !condition_live;
        let mut live = self.validation_branch(arena, parts.then_body, parts.cond_bind.as_deref().map(|n| (n, readonly)), vc, target);
        for (bind, cond, body) in parts.elifs {
            let readonly = bind.is_some() && self.validation_cond_readonly(arena, *cond, vc);
            let condition_live = self.validation_expr(arena, *cond, vc, (bind.is_some() && !readonly).then_some(NO_TY));
            vc.dead |= !condition_live;
            live |= self.validation_branch(arena, body, bind.as_deref().map(|n| (n, readonly)), vc, target);
        }
        live |= self.validation_branch(arena, parts.else_body, None, vc, target);
        vc.dead = dead;
        live
    }

    pub(super) fn validation_arms(&mut self, arena: &Arena, scrut: ExprId, arms: &[MatchArm], vc: &mut ValidationCtx<'_>, target: Option<TyId>) -> bool {
        if !self.validation_expr(arena, scrut, vc, None) { return false; }
        let sty = self.expr_ty[scrut.0 as usize];
        let enum_ty = (sty != NO_TY).then(|| self.types.enum_id_of(sty)).flatten();
        let mut live = sty == NO_TY || !super::safety_util::match_is_exhaustive(&self.types, sty, arms);
        for arm in arms {
            let mark = vc.policy.locals.len();
            if let Some((eid, borrowed)) = enum_ty {
                let mut bindings = Vec::new();
                super::patterns::bindings(&arm.pat, &self.types.enums[eid.0 as usize], &mut |_, name, ty| bindings.push((name.to_owned(), ty)));
                let readonly = borrowed && self.const_rooted(arena, scrut, &vc.facts.constants, &vc.policy);
                for (name, ty) in bindings {
                    let owner = vc.facts.is_move(ty);
                    if !(borrowed && owner) { self.const_check_match(arena, scrut, ty, &vc.facts.constants, &vc.policy); }
                    vc.policy.bind(&name, readonly && owner);
                }
            }
            live |= self.validation_block(arena, &arm.body, vc, target);
            vc.policy.locals.truncate(mark);
        }
        live
    }

    pub(super) fn validation_block(&mut self, arena: &Arena, body: &[StmtId], vc: &mut ValidationCtx<'_>, target: Option<TyId>) -> bool {
        let mark = vc.policy.locals.len();
        let mut live = !vc.dead;
        let mut defers = Vec::new();
        for (i, &sid) in body.iter().enumerate() {
            if !live { break; }
            let tail = if i + 1 == body.len() { target } else { None };
            let (stmt, span) = arena.get_stmt(sid);
            match stmt {
                Stmt::DeclVar { name, value, .. } => {
                    let ty = self.stmt_var_ty.get(&sid).copied().unwrap_or(NO_TY);
                    self.validation_slot(vc, ty);
                    if let Some(id) = value { live = self.validation_expr(arena, *id, vc, Some(ty)); }
                    else if !vc.frame_only && self.requires_value(ty, !vc.policy.skip_checks && !vc.policy.fn_has_mem) {
                        self.emit_nonnull(span, "variable", name, ty);
                    }
                    vc.policy.bind(name, false);
                }
                Stmt::Assign { target, op, value } => {
                    let place = arena.get_expr(*target).0;
                    let ty = self.expr_ty[target.0 as usize];
                    let store = matches!(op, AssignOp::Set | AssignOp::QQ) && !matches!(place, Expr::Ident(n) if n == "_");
                    let dest = store.then_some(ty);
                    if let Expr::Ident(name) = place {
                        if name == "_" && matches!(arena.get_expr(*value).0, Expr::Slice { .. }) { self.projection_read(arena, *value, vc); }
                        let inferred = *op == AssignOp::Set && store && self.is_local_expr(*target) && !vc.policy.bound(name);
                        let rhs_live = if inferred { self.validation_binding_value(arena, *value, vc, ty) }
                            else { self.validation_expr(arena, *value, vc, dest) };
                        live = *op == AssignOp::QQ || rhs_live;
                        if inferred {
                            self.validation_slot(vc, ty);
                            vc.policy.bind(name, false);
                        }
                    } else {
                        if self.warn_leaks && !vc.dead {
                            if let Expr::Field { base, .. } | Expr::Index { base, .. } = *place {
                                self.warn_projection_once(arena, &mut vc.seen_projections, vc.facts, self.field_root(arena, base));
                            } else if *op != AssignOp::Set { self.warn_deref(arena, vc, *target, true); }
                        }
                        // Reserve computed addresses first. A present optional skips its right side.
                        if *op == AssignOp::QQ || target_first(arena, indirect_target(arena, *target)) {
                            live = self.validation_expr(arena, *target, vc, None);
                            let rhs_live = self.validation_operand(arena, *value, vc, dest, live);
                            if *op != AssignOp::QQ { live = rhs_live; }
                        } else {
                            live = self.validation_expr(arena, *value, vc, dest);
                            live = self.validation_operand(arena, *target, vc, None, live);
                        }
                        self.const_check_write(arena, *target, &vc.facts.constants, &vc.policy);
                    }
                }
                Stmt::UseBind { name, value } => {
                    let ty = self.stmt_var_ty.get(&sid).copied().unwrap_or(NO_TY);
                    live = self.validation_expr(arena, *value, vc, Some(ty)); self.validation_slot(vc, ty); vc.policy.bind(name, false);
                }
                Stmt::Unpack { names, value, shadow } => {
                    live = self.validation_expr(arena, *value, vc, Some(NO_TY));
                    let ty = self.expr_ty[value.0 as usize];
                    if ty != NO_TY && let Ty::Struct(sid) = *self.types.get(ty) {
                        for (name, field) in names.iter().zip(&self.types.structs[sid.0 as usize].fields) {
                            if name != "_" && (*shadow || !vc.policy.bound(name)) { self.validation_slot(vc, field.ty); vc.policy.bind(name, false); }
                        }
                    }
                }
                Stmt::Expr(id) => {
                    if tail.is_none() && matches!(arena.get_expr(*id).0, Expr::Slice { .. }) { self.projection_read(arena, *id, vc); }
                    live = self.validation_expr(arena, *id, vc, tail);
                }
                Stmt::IncDec { target, .. } => { live = self.validation_expr(arena, *target, vc, None); self.const_check_write(arena, *target, &vc.facts.constants, &vc.policy); }
                Stmt::With(id) => {
                    let readonly = self.const_rooted(arena, *id, &vc.facts.constants, &vc.policy) || !self.is_ty(*id, |t| matches!(t, Ty::Ptr { .. }));
                    live = self.validation_expr(arena, *id, vc, Some(NO_TY));
                    if let Some((key, _)) = self.stmt_with_key.get(&sid) { vc.policy.with_const.insert(key.clone(), readonly); }
                }
                Stmt::Return(value) => {
                    if value.is_none_or(|id| self.validation_expr(arena, id, vc, Some(vc.ret))) { vc.exits |= RETURN; }
                    live = false;
                }
                Stmt::Fail(_) => {
                    if arena.fail_payloads.get(&sid).is_none_or(|&id| self.validation_expr(arena, id, vc, None)) { vc.exits |= RETURN; }
                    live = false;
                }
                Stmt::Break => { vc.exits |= BREAK; live = false; }
                Stmt::Continue => { vc.exits |= CONTINUE; live = false; }
                Stmt::Guard { cond, action } => {
                    live = self.validation_expr(arena, *cond, vc, None);
                    let exit = match action {
                        GuardAction::Return(Some(id)) if !self.validation_operand(arena, *id, vc, Some(vc.ret), live) => 0,
                        GuardAction::Fail(_) if arena.fail_payloads.get(&sid).is_some_and(|&id| !self.validation_operand(arena, id, vc, None, live)) => 0,
                        GuardAction::Return(_) | GuardAction::Fail(_) => RETURN,
                        GuardAction::Break => BREAK,
                        GuardAction::Continue => CONTINUE,
                    };
                    if live { vc.exits |= exit; }
                }
                Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                    live = self.validation_choices(arena, &super::stmt::IfParts { cond_bind, cond: *cond, then_body, elifs, else_body }, vc, tail);
                }
                Stmt::Match { scrut, arms } => live = self.validation_arms(arena, *scrut, arms, vc, tail),
                Stmt::While { bind, cond, invs, body } => {
                    let readonly = bind.is_some() && self.validation_cond_readonly(arena, *cond, vc);
                    live = self.validation_expr(arena, *cond, vc, (bind.is_some() && !readonly).then_some(NO_TY));
                    for &id in invs { self.validation_operand(arena, id, vc, None, live); }
                    let outer = std::mem::take(&mut vc.exits);
                    let dead = vc.dead; vc.dead |= !live;
                    self.validation_branch(arena, body, bind.as_deref().map(|n| (n, readonly)), vc, None);
                    vc.dead = dead;
                    if !vc.frame_only && matches!(arena.get_expr(*cond).0, Expr::Bool(true)) && vc.exits & BREAK == 0 {
                        vc.loop_tail = true;
                        live = false;
                    }
                    vc.exits = outer | (vc.exits & RETURN);
                }
                Stmt::ForRange { var, start, end, filter, invs, body, .. } => {
                    live = self.validation_expr(arena, *start, vc, None); live = self.validation_operand(arena, *end, vc, None, live);
                    let mark = vc.policy.locals.len(); vc.policy.bind(var, false);
                    let mut enters = live;
                    if let Some(id) = filter { enters = self.validation_operand(arena, *id, vc, None, enters); }
                    for &id in invs { self.validation_operand(arena, id, vc, None, enters); }
                    let outer = std::mem::take(&mut vc.exits);
                    let dead = vc.dead; vc.dead |= !enters;
                    self.validation_block(arena, body, vc, None); vc.policy.locals.truncate(mark);
                    vc.exits = outer | (vc.exits & RETURN);
                    vc.dead = dead;
                }
                Stmt::ForIter { idx_var, var, iter, filter, invs, body } => {
                    live = self.validation_expr(arena, *iter, vc, None);
                    let ty = self.stmt_var_ty.get(&sid).copied().unwrap_or(NO_TY);
                    self.const_check_for(arena, *iter, ty, span, &vc.facts.constants, &vc.policy);
                    let mark = vc.policy.locals.len(); vc.policy.bind(var, false);
                    if let Some(name) = idx_var { vc.policy.bind(name, false); }
                    let mut enters = live;
                    if let Some(id) = filter { enters = self.validation_operand(arena, *id, vc, None, enters); }
                    for &id in invs { self.validation_operand(arena, id, vc, None, enters); }
                    let outer = std::mem::take(&mut vc.exits);
                    let dead = vc.dead; vc.dead |= !enters;
                    self.validation_block(arena, body, vc, None); vc.policy.locals.truncate(mark);
                    vc.exits = outer | (vc.exits & RETURN);
                    vc.dead = dead;
                }
                Stmt::Defer(body) => defers.push((body, vc.policy.locals.len(), std::mem::take(&mut vc.exits))),
                Stmt::Trust { body, .. } => {
                    let old = std::mem::replace(&mut vc.policy.skip_checks, true);
                    live = self.validation_branch(arena, body, None, vc, tail); vc.policy.skip_checks = old;
                }
            }
        }
        // Only exits after registration run this cleanup. A terminating cleanup
        // cuts off earlier cleanups on its path, but leaves earlier exits intact.
        for (body, locals, earlier) in defers.into_iter().rev() {
            vc.policy.locals.truncate(locals);
            let old = std::mem::replace(&mut vc.policy.in_defer, true);
            if (live || vc.exits != 0) && !self.validation_block(arena, body, vc, None) {
                live = false;
                vc.exits = 0;
            }
            vc.policy.in_defer = old;
            vc.exits |= earlier;
        }
        vc.policy.locals.truncate(mark);
        live
    }
}
