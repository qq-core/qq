//! AST evaluation order and exit edges. Every operation has a source site.
use super::*;
use control::Lowered;
use crate::ast::{CatchArm, FPart, GuardAction, Pattern, UnOp};
use crate::check::stmt::IfParts;
mod call;
mod control;
mod contracts;
mod binding;
mod local_read;
mod loops;

#[derive(Clone, Copy)]
struct Tail { dst: u32, origin: Option<ExprId>, take: bool, returning: bool }

#[derive(Clone, Copy)]
enum Read { Value, Callback, Address }

enum ArmBinding<'a> {
    Match(&'a Pattern, Span),
    Catch(ExprId, usize, &'a CatchArm),
}

impl<'a> Walker<'a> {
    pub(super) fn expr_value(&mut self, id: ExprId) -> u32 { self.input(id, false) }

    pub(super) fn input(&mut self, id: ExprId, take: bool) -> u32 { self.value(id, take, false, false) }

    fn value(&mut self, id: ExprId, take: bool, returning: bool, callback: bool) -> u32 {
        self.lower(id, take, returning, if callback { Read::Callback } else { Read::Value }).place
    }

    fn lower(&mut self, id: ExprId, take: bool, returning: bool, read: Read) -> Lowered {
        if self.cfg.failed || self.depth >= 512 { self.cfg.failed = true; return Lowered::unknown(SC_NO); }
        self.depth += 1;
        let e = self.expr(id);
        self.cfg.expr_seen |= 1 << expr_kind(e);
        let dst = self.temp();
        let take = take || (matches!(read, Read::Callback) && self.computed_receiver(id));
        let val = self.eval(id, e, dst, take, returning, read);
        if matches!(e, Expr::Call { .. } | Expr::Catch { .. }) && !self.closed() {
            self.discard_errors(id, None);
        }
        if matches!(e, Expr::StructLit { .. } | Expr::ArrayLit(_) | Expr::IfExpr { .. } | Expr::MatchExpr { .. } | Expr::Trust { .. }
            | Expr::Catch { .. } | Expr::Try(_) | Expr::Coalesce { .. }) {
            self.add_temp_drop(id, val.place);
        }
        self.depth -= 1;
        val
    }

    fn eval(&mut self, id: ExprId, e: &'a Expr, dst: u32, take: bool, returning: bool, read: Read) -> Lowered {
        let mut truth = None;
        let mut copied_field = false;
        let callback = matches!(read, Read::Callback);
        let out = Tail { dst, origin: Some(id), take, returning };
        let assign = op(SC_ASSIGN).data(dst, SC_NO, SC_NO);
        let mut operation = match *e {
            Expr::Bool(value) => { truth = Some(value); assign }
            Expr::Int(_) | Expr::Float(_) | Expr::Char(_) | Expr::Str(_)
            | Expr::None | Expr::DotIdent(_) => assign,
            Expr::Ident(_) => {
                let src = self.place(id);
                truth = self.bool_inputs.read(&self.cfg, src);
                op(SC_COPY).data(dst, src, src)
            }
            // Checked constants do not evaluate the receiver used to resolve the field.
            Expr::Field { .. } if matches!(self.c.expr_res.get(&id), Some(ExprRes::TypeSize(_) | ExprRes::TypeAlign(_)
                | ExprRes::Const(_) | ExprRes::ConstStr(_) | ExprRes::FloatConst(_))) => assign,
            Expr::Unary { inner, .. } | Expr::Deref(inner) | Expr::Field { base: inner, .. }
            | Expr::GenericRef { base: inner, .. } => {
                let recv = matches!(e, Expr::Field { .. }) && (callback || self.callback_field(id));
                let selected = if matches!(e, Expr::Field { .. }) { self.scalar_field(id, inner, true) } else { None };
                let inner_read = if recv { Read::Callback } else { Read::Value };
                let a = selected.map_or_else(|| self.lower(inner, false, false, inner_read), Lowered::unknown);
                copied_field = matches!(e, Expr::Field { .. }) && !matches!(read, Read::Address) && selected.is_none();
                if matches!(e, Expr::Unary { op: UnOp::Not, .. }) { truth = a.truth.map(|v| !v); }
                let p = selected.unwrap_or_else(|| if matches!(e, Expr::Deref(_) | Expr::Field { .. }) { self.place(id) } else { SC_NO });
                op(SC_COPY).sub(self.scalar(id)).data(dst, a.place, p)
            }
            Expr::Binary { op: bin, lhs, rhs } => {
                if matches!(bin, BinOp::LogAnd | BinOp::LogOr) { return self.logical(id, dst, bin, lhs, rhs); }
                let a = self.expr_value(lhs);
                let b = self.expr_value(rhs);
                assign.sub(bin_code(bin)).data(dst, a, b)
            }
            Expr::ChainedCmp { ref vals, ref ops } => {
                if let Some((&head, rest)) = vals.split_first() && self.scalar_comparisons(head, rest) {
                    return self.comparisons(id, dst, head, rest, Some(ops));
                }
                let mut last = SC_NO;
                for &x in vals { last = self.expr_value(x); }
                assign.data(dst, last, SC_NO).targets(ops.len() as u32, 0)
            }
            Expr::InList { val, ref items } => {
                if self.scalar_comparisons(val, items) { return self.comparisons(id, dst, val, items, None); }
                let a = self.expr_value(val);
                let mut b = SC_NO;
                for &x in items { b = self.expr_value(x); }
                assign.data(dst, a, b).targets(items.len() as u32, 0)
            }
            Expr::Call { callee, ref args, .. } => return Lowered::unknown(self.call(id, callee, args)),
            Expr::Index { base, idx, .. } => {
                let a = self.value(base, false, false, callback);
                let b = self.expr_value(idx);
                op(SC_COPY).sub(self.scalar(id)).data(dst, a, b)
            }
            Expr::Slice { base, start, end } => {
                let a = self.expr_value(base);
                for x in [start, end].into_iter().flatten() { self.expr_value(x); }
                op(SC_BORROW).data(dst, a, self.bind_temp(base, a)).aux(start.map_or(SC_NO, |x| x.0))
                    .targets(end.map_or(SC_NO, |x| x.0), 0).flag(true)
            }
            Expr::AddrOf(inner) => {
                let a = self.lower(inner, false, false, Read::Address).place;
                op(SC_BORROW).data(dst, a, self.address_place(inner, a, 0)).flag(true)
            }
            Expr::Cast { inner, .. } => {
                let borrow = self.view_target(inner, self.c.ty_of(id));
                let a = self.operand(inner, take && !borrow, returning);
                if borrow {
                    op(SC_BORROW).data(dst, a, self.bind_temp(inner, a)).flag(true)
                } else {
                    if take && returning {
                        self.transfer_return_cast(id, inner, a, dst);
                    }
                    assign.data(dst, a, SC_NO)
                }
            }
            Expr::StructLit { ref fields, .. } => {
                if self.block != self.cfg.entry { self.expr_op(id, op(SC_UNINIT).data(SC_NO, SC_NO, dst).flag(true)); }
                let ty = self.c.ty_of(id);
                let fs = match self.c.types.get(ty) {
                    Ty::Struct(s) => self.c.types.structs[s.0 as usize].fields.as_slice(),
                    _ => &[],
                };
                for (i, f) in fields.iter().enumerate() {
                    let index = f.name.as_ref().and_then(|n| fs.iter().position(|v| v.name == *n)).unwrap_or(i);
                    self.init_value(id, dst, index, f.value, fs.get(index).map(|f| f.ty));
                }
                if self.facts.send(ty) { self.expr_op(id, op(SC_CHECK_SEND).sub(2).data(SC_NO, dst, SC_NO).aux(ty.0)); }
                assign.targets(fields.len() as u32, 0)
            }
            Expr::ArrayLit(ref items) => {
                if self.block != self.cfg.entry { self.expr_op(id, op(SC_UNINIT).data(SC_NO, SC_NO, dst).flag(true)); }
                let elem = match *self.c.types.get(self.c.ty_of(id)) {
                    Ty::Array { inner, .. } | Ty::Slice { inner, .. } => Some(inner),
                    _ => None,
                };
                for (i, &v) in items.iter().enumerate() { self.init_value(id, dst, i, v, elem); }
                assign.targets(items.len() as u32, 0)
            }
            Expr::IfExpr { ref cond_bind, cond, ref then_body, ref elifs, ref else_body } => {
                self.if_else(id, IfParts { cond_bind, cond, then_body, elifs, else_body }, Some(out));
                return Lowered::unknown(dst);
            }
            Expr::MatchExpr { scrut, ref arms } => {
                self.match_arms(Ok(id), scrut, arms, Some(out));
                return Lowered::unknown(dst);
            }
            Expr::Catch { inner, ref arms, .. } => {
                self.catch(id, inner, arms, out);
                return Lowered::unknown(dst);
            }
            Expr::Try(inner) | Expr::Coalesce { lhs: inner, .. } => {
                let a = self.operand(inner, take, false);
                if self.operand_exited() { return Lowered::unknown(SC_NO); }
                let yes = self.cfg.new_block();
                let no = self.cfg.new_block();
                let join = self.cfg.new_block();
                self.expr_op(id, jump(yes, no).data(SC_NO, a, SC_NO).flag(matches!(e, Expr::Try(_))));
                if matches!(e, Expr::Try(_)) {
                    self.propagate(no, id, a);
                }
                self.block = yes;
                self.branch_value(Tail { take: false, ..out }, inner, a);
                self.expr_goto(join, id);
                if let Expr::Coalesce { rhs, .. } = *e {
                    self.block = no;
                    let b = self.result_input(rhs, take, false, self.view_use(Some(id)));
                    self.branch_value(out, rhs, b);
                    self.expr_goto(join, id);
                }
                self.block = join;
                return Lowered::unknown(dst);
            }
            Expr::Trust { ref body, .. } => {
                self.expr_op(id, op(SC_TRUST).sub(SC_TRUST_ENTER).targets(body.len() as u32, 0));
                self.trusted_tail(body, Some(out));
                if !self.closed() { self.expr_op(id, op(SC_TRUST).sub(SC_TRUST_EXIT)); }
                return Lowered::unknown(dst);
            }
            Expr::Lambda { ref params, .. } => {
                self.lambda_captures(id, dst);
                assign.targets(params.len() as u32, 0)
            }
            Expr::FStr(ref parts) => {
                for part in parts { if let FPart::Expr(x, _) = part { self.expr_value(*x); } }
                // Formatting materializes an owning buffer even when the call consumes a read-only view.
                if !self.operand_exited() { self.temp_drops.push((id, dst)); }
                // Interpolations are evaluated above and do not occupy call operand slots.
                op(SC_CALL).data(dst, SC_NO, SC_NO).flag(true)
            }
        };
        if take && operation.kind == SC_COPY {
            operation.flags = self.projection_use(id, operation.place, returning);
        }
        self.expr_op(id, operation);
        if copied_field { self.finish_scalar_field(id); }
        if matches!(e, Expr::Ident(_) | Expr::Field { .. } | Expr::GenericRef { .. })
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::FnVal(_)))
        {
            self.expr_op(id, op(SC_CHECK_SEND).sub(1).aux(id.0));
        }
        Lowered { place: dst, truth }
    }

    // Keep earlier operands pending through call and aggregate evaluation.
    // An owning return transfers the completed cast on this path.
    fn transfer_return_cast(&mut self, id: ExprId, inner: ExprId, src: u32, dst: u32) {
        let from = self.c.ty_of(inner);
        let to = self.c.ty_of(id);
        let carries_owner = from == to || matches!(self.c.types.get(to), Ty::Opt(ty) if *ty == from);
        if carries_owner && self.facts.owns(from) && let Some(last) = self.temp_drops.last_mut() && last.1 == src {
            *last = (id, dst);
        }
    }

    // Keep trust boundaries among the defers. A nonlocal exit drops the inner
    // locals and leaves trust before running the cleanup of the enclosing scope.
    fn trusted_tail(&mut self, body: &'a [StmtId], output: Option<Tail>) {
        let mark = self.defers.len();
        self.defers.push(Defer {
            stmt: StmtId(SC_NO), start: 0, locals: self.locals.len(), body: &[], bindings: Vec::new(),
        });
        self.tail(body, output);
        self.defers.truncate(mark);
    }

    fn drop_locals(&mut self, range: std::ops::Range<usize>, origin: Option<ExprId>, span: Span, skip: u32) {
        for i in range.rev() {
            let v = &self.locals[i];
            let moved = self.cfg.places.get(skip as usize).zip(self.cfg.places.get(v.place as usize))
                .is_some_and(|(a, b)| a.root_kind == b.root_kind && a.root == b.root);
            let indirect = v.managed && matches!(self.c.types.get(v.ty), Ty::Ptr { .. }) && self.c.stmt_close.contains_key(&v.stmt);
            if indirect || !moved && self.facts.owns(v.ty) {
                let drop = op(SC_DROP).data(SC_NO, SC_NO, v.place).aux(v.stmt.0).targets(v.ty.0, 0);
                let drop = drop.flag(v.managed);
                if indirect && span == self.source_span {
                    // Use the keyword range for cleanup and keep the binding copy's point distinct.
                    let site = self.stmt_ref(v.stmt).1;
                    self.record(origin, Span { end: site.start + "use".len() as u32, ..site }, drop);
                } else { self.point(origin, span, drop); }
            }
        }
    }

    fn tail(&mut self, body: &'a [StmtId], output: Option<Tail>) {
        let (Some(out), Some((&last, head))) = (output, body.split_last()) else { return self.stmts(body) };
        let mark = self.mark();
        self.sequence(head);
        if !self.closed() {
            if let Stmt::Expr(e) = *self.stmt_ref(last).0 {
                self.tail_value(out, e);
            } else {
                self.stmt(last, output);
            }
        }
        self.leave_scope(mark, self.source_span);
    }

    fn catch(&mut self, id: ExprId, inner: ExprId, arms: &'a [CatchArm], out: Tail) {
        // A discarded catch may handle an error without writing this iteration's result.
        if self.block != self.cfg.entry {
            self.expr_op(id, op(SC_UNINIT).data(SC_NO, SC_NO, out.dst).flag(true));
        }
        let value = self.input(inner, out.take);
        let arms = arms.iter().enumerate().map(|(i, a)| (a.body.as_slice(), ArmBinding::Catch(id, i, a)));
        self.arms(Ok(id), inner, arms, control::Dispatch::Catch(value), Some(out));
    }

    // The checked plan distinguishes each handler from the discarded remainder.
    fn discard_errors(&mut self, id: ExprId, arm: Option<usize>) {
        for &(at, method) in self.c.drops.implicit.discards(id) {
            if at == arm { self.expr_op(id, op(SC_DROP).sub(SC_DROP_ERROR).aux(method.0)); }
        }
    }

    fn bind_catch_arm(&mut self, id: ExprId, ai: usize, arm: &'a CatchArm) {
        self.discard_errors(id, Some(ai));
        let Some(name) = arm.bind.as_deref() else { return };
        let place = self.bind(name);
        let span = self.span(id);
        let ty = self.c.drops.implicit.catch_types.get(&(id, ai)).copied().unwrap_or(self.c.types.str_);
        if !self.facts.owns(ty) {
            self.point(None, span, op(SC_ASSIGN).data(place, SC_NO, SC_NO));
            return;
        }
        // Each handler entry receives a fresh owner independently of the call's success value.
        self.point(None, span, op(SC_UNINIT).data(place, SC_NO, place).flag(true));
        let mut bind = op(SC_MOVE).data(place, SC_NO, place).aux(ty.0);
        bind.flags = SC_BIND_PAYLOAD;
        self.point(None, span, bind);
        self.locals.push(Local { place, ty, stmt: StmtId(SC_NO), managed: false });
    }

    fn if_else(&mut self, origin: ExprId, parts: IfParts<'a>, output: Option<Tail>) {
        let cond = self.optional_value(parts.cond, parts.cond_bind.is_some());
        if self.operand_exited() { return; }
        let yes = self.cfg.new_block();
        let mut no = self.cfg.new_block();
        let join = self.cfg.new_block();
        let site = if parts.cond_bind.is_some() { parts.cond } else { origin };
        self.expr_op(site, cond.guard(parts.cond, yes, no));
        let skipped = self.enter_arm(yes);
        let mark = self.mark();
        self.bind_opt(parts.cond_bind.as_deref(), parts.cond, cond.place);
        self.tail(parts.then_body, output);
        self.leave_scope(mark, self.span(parts.cond));
        self.finish_arm(skipped, join, origin);
        let mut skipped_else = self.enter_arm(no);
        for (i, (bind, c, body)) in parts.elifs.iter().enumerate() {
            no = if i + 1 < parts.elifs.len() || !parts.else_body.is_empty() { self.cfg.new_block() } else { join };
            let val = self.optional_value(*c, bind.is_some());
            let yes = self.cfg.new_block();
            self.expr_op(if bind.is_some() { *c } else { origin }, val.guard(*c, yes, no));
            let skipped = self.enter_arm(yes);
            let mark = self.mark();
            self.bind_opt(bind.as_deref(), *c, val.place);
            self.tail(body, output);
            self.leave_scope(mark, self.span(*c));
            self.finish_arm(skipped, join, origin);
            skipped_else = skipped_else.or(self.enter_arm(no));
        }
        self.tail(parts.else_body, output);
        self.finish_arm(skipped_else, join, origin);
        self.block = join;
    }

    fn var_ty(&self, sid: StmtId) -> TyId {
        self.c.stmt_var_ty.get(&sid).copied().unwrap_or(self.c.types.error)
    }

    fn finish(&mut self, sid: Option<StmtId>, value: Option<ExprId>, failed: bool) {
        let mut v = value.map_or(SC_NO, |e| self.operand(e, self.facts.moves(if failed { self.c.ty_of(e) } else { self.ret }), true));
        let mut skip = SC_NO;
        if let Some(e) = value {
            if !failed { self.check_returned_closure(e, v, false); }
            if !failed && self.view_target(e, self.ret) {
                let dst = self.temp();
                let p = self.bind_temp(e, v);
                self.expr_op(e, op(SC_BORROW).data(dst, v, p).flag(true));
                v = dst;
            } else if matches!(self.expr(e), Expr::Ident(_)) { skip = self.place(e); }
        }
        self.finish_value(sid, v, skip, failed);
    }

    fn finish_value(&mut self, sid: Option<StmtId>, mut v: u32, skip: u32, failed: bool) {
        let span = sid.map_or(self.source_span, |s| self.stmt_ref(s).1);
        self.pending_drops(span, v, 0);
        self.temp_drops.truncate(self.temp_base);
        if !failed { v = self.success(v, sid.is_none()); }
        if self.operand_exited() { return; }
        self.exit_cleanup(None, span, skip, sid.is_some());
        let ret = op(SC_EXIT).sub(SC_RETURN).data(SC_NO, v, SC_NO).flag(failed);
        if let Some(id) = sid { self.stmt_op(id, ret); }
        else if !self.closed() { self.point(None, span, ret.aux(SC_NO)); }
    }

    fn stmt(&mut self, id: StmtId, output: Option<Tail>) {
        let (st, span) = self.stmt_ref(id);
        self.cfg.stmt_seen |= 1 << stmt_kind(st);
        let mut keep = SC_NO;
        // Nested statements own only their suffix of the pending temporaries.
        let base = std::mem::replace(&mut self.temp_base, self.temp_drops.len());
        match *st {
            Stmt::Assign { target, op, value } => keep = self.assign(id, target, value, op),
            Stmt::IncDec { target, inc } => {
                let (p, read) = self.store_target(target, true);
                self.stmt_op(id, op(SC_ASSIGN).sub(if inc { 2 } else { 3 }).data(p, read, p).aux(1));
                self.next_generation(p, p, false);
            }
            Stmt::DeclVar { ref name, value, .. } => keep = self.declare(id, name, value, false),
            Stmt::UseBind { ref name, value } => keep = self.declare(id, name, Some(value), true),
            Stmt::Expr(e) => { self.result_input(e, false, false, Some(ViewUse::Discard)); }
            Stmt::Return(e) => self.finish(Some(id), e, false),
            Stmt::Fail(_) => self.finish(Some(id), self.c.program.arena.fail_payloads.get(&id).copied(), true),
            Stmt::Guard { cond, ref action } => {
                let v = self.condition(cond);
                let pass = self.cfg.new_block();
                let exit = self.cfg.new_block();
                self.stmt_op(id, v.guard(cond, pass, exit));
                self.block = exit;
                match *action {
                    GuardAction::Return(e) => self.finish(Some(id), e, false),
                    GuardAction::Break => self.jump_loop(id, true),
                    GuardAction::Continue => self.jump_loop(id, false),
                    GuardAction::Fail(_) => self.finish(Some(id), self.c.program.arena.fail_payloads.get(&id).copied(), true),
                }
                self.block = pass;
            }
            Stmt::Break | Stmt::Continue => self.jump_loop(id, matches!(st, Stmt::Break)),
            Stmt::If { ref cond_bind, cond, ref then_body, ref elifs, ref else_body } => {
                self.if_else(cond, IfParts { cond_bind, cond, then_body, elifs, else_body }, output);
            }
            Stmt::While { ref bind, cond, ref invs, ref body } => {
                self.loop_stmt(id, body, invs, None, Loop::While(cond, bind.as_deref()));
            }
            Stmt::ForRange { ref var, start, end, ref body, filter, inclusive, ref invs } => {
                let lo = self.expr_value(start);
                let hi = self.expr_value(end);
                self.loop_stmt(id, body, invs, filter, Loop::Range(lo, hi, var, inclusive));
            }
            Stmt::ForIter { iter, ref idx_var, ref var, ref body, filter, ref invs } => {
                let (first, iv) = (self.cfg.ops.len() as u32, self.expr_value(iter));
                let it = self.temp();
                self.stmt_op(id, op(SC_CALL).sub(3).data(it, iv, SC_NO).aux(first).flag(self.facts.moves(self.var_ty(id))));
                self.loop_stmt(id, body, invs, filter, Loop::Iter(it, var, idx_var.as_deref()));
            }
            Stmt::Match { scrut, ref arms } => self.match_arms(Err(id), scrut, arms, output),
            Stmt::Defer(ref body) => self.defers.push(Defer {
                stmt: id, start: self.cfg.ops.len(), locals: self.locals.len(), body, bindings: self.bindings.clone(),
            }),
            Stmt::Trust { ref body, .. } => {
                self.stmt_op(id, op(SC_TRUST).sub(SC_TRUST_ENTER).targets(body.len() as u32, 0));
                self.trusted_tail(body, output);
                if !self.closed() { self.stmt_op(id, op(SC_TRUST).sub(SC_TRUST_EXIT)); }
            }
            Stmt::With(e) => {
                let v = self.expr_value(e);
                let p = self.bind_temp(e, v);
                let dst = self.c.stmt_with_key.get(&id).map_or(SC_NO, |(key, _)| self.bind(key));
                if dst != SC_NO { self.locals.push(Local { place: dst, ty: self.c.ty_of(e), stmt: id, managed: false }); }
                self.stmt_op(id, op(SC_BORROW).sub(2).data(dst, v, p));
            }
            Stmt::Unpack { ref names, value, shadow } => keep = self.unpack(id, names, value, shadow),
        }
        if self.closed() { self.temp_drops.truncate(self.temp_base); }
        else if output.is_none() { self.flush(span, keep); }
        self.temp_base = base;
    }

    fn sequence(&mut self, body: &'a [StmtId]) {
        for &id in body { if self.closed() { break; } self.stmt(id, None); }
    }

    fn stmts(&mut self, body: &'a [StmtId]) {
        let mark = self.mark();
        self.sequence(body);
        self.leave_scope(mark, self.source_span);
    }

    pub(super) fn body(&mut self, body: &'a [StmtId]) {
        for ty in self.params().iter().map(|p| p.1).chain([self.ret]) {
            if self.facts.send(ty) { self.point(None, self.source_span, op(SC_CHECK_SEND).sub(2).aux(ty.0)); }
        }
        if self.cfg.cutover { self.requirements(); }
        let tail = if self.ret == self.c.types.void { None } else { body.split_last() };
        if let Some((&last, head)) = tail && let Stmt::Expr(e) = *self.stmt_ref(last).0 {
            self.body_prefix(head);
            if !self.closed() { self.finish(None, Some(e), false); }
        } else if let Some((&last, head)) = tail
            && matches!(self.stmt_ref(last).0, Stmt::If { .. } | Stmt::Match { .. } | Stmt::Trust { .. }) {
            let dst = self.temp();
            let out = Some(Tail { dst, origin: None, take: self.facts.moves(self.ret), returning: true });
            if self.contract_scope.is_some() {
                self.body_prefix(head);
                if !self.closed() { self.stmt(last, out); }
                if !self.closed() { self.finish_value(None, dst, SC_NO, false); }
            } else {
                self.tail(body, out);
                if !self.closed() {
                    self.flush(self.source_span, dst);
                    let ret = op(SC_EXIT).sub(SC_RETURN).data(SC_NO, dst, SC_NO).aux(SC_NO);
                    self.point(None, self.source_span, ret);
                }
            }
        } else {
            if self.contract_scope.is_some() { self.body_prefix(body); } else { self.stmts(body); }
            if !self.closed() { self.finish(None, None, false); }
        }
    }
}

enum Loop<'a> { While(ExprId, Option<&'a str>), Range(u32, u32, &'a str, bool), Iter(u32, &'a str, Option<&'a str>) }
