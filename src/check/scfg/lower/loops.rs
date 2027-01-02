//! Loop guards, per-item invariants and cleanup edges.
use super::*;

impl Checked {
    // Only use exact, nontrapping arithmetic for loop reachability.
    pub(in super::super) fn range_bound(&self, id: ExprId, depth: u8) -> Option<u64> {
        if self.ty_of(id) != self.types.u64_ { return None; }
        match (self.program.arena.get_expr(id).0, self.expr_res.get(&id)) {
            (Expr::Int(n), _) | (Expr::Ident(_), Some(ExprRes::Const(n))) => Some(*n),
            (Expr::Binary { op, lhs, rhs }, _) if depth != 0
                && matches!(op, BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Rem) => {
                let a = self.range_bound(*lhs, depth - 1)?;
                let b = self.range_bound(*rhs, depth - 1)?;
                match op {
                    BinOp::Add => a.checked_add(b),
                    BinOp::Sub => a.checked_sub(b),
                    BinOp::Mul => a.checked_mul(b),
                    BinOp::Div => a.checked_div(b),
                    BinOp::Rem => a.checked_rem(b),
                    _ => None,
                }
            }
            _ => None,
        }
    }

    pub(in super::super) fn range_nonempty(&self, sid: StmtId) -> Option<bool> {
        let Stmt::ForRange { start, end, inclusive, .. } = *self.program.arena.get_stmt(sid).0 else {
            return None;
        };
        let (lo, hi) = (self.range_bound(start, 8)?, self.range_bound(end, 8)?);
        Some(lo < hi || lo == hi && inclusive)
    }
}

impl<'a> Walker<'a> {
    fn invariants(&mut self, invs: &[ExprId]) {
        for &id in invs { self.condition(id); }
    }

    pub(super) fn loop_stmt(
        &mut self, sid: StmtId, body: &'a [StmtId], invs: &[ExprId], filter: Option<ExprId>, kind: Loop<'a>,
    ) {
        let span = self.stmt_ref(sid).1;
        let head = self.cfg.new_block();
        let body_bb = self.cfg.new_block();
        let done = self.cfg.new_block();
        self.stmt_op(sid, jump(head, head));
        let mark = self.mark();
        self.block = head;
        // Plain while and exclusive, unfiltered ranges check even the final failed test.
        let paired = !invs.is_empty() && match kind {
            Loop::While(_, bind) => bind.is_some(),
            Loop::Range(.., inclusive) => inclusive || filter.is_some(),
            Loop::Iter(..) => true,
        };
        let index = if let Loop::Range(_, _, name, _) = kind { self.bind(name) } else { SC_NO };
        if !paired { self.invariants(invs); }
        let empty_iter = matches!(self.stmt_ref(sid).0, Stmt::ForIter { iter, .. }
            if matches!(self.c.types.get(self.c.ty_of(*iter)), Ty::Array { len: 0, .. }));
        if empty_iter {
            // Finish source cleanup before lowering the unreachable item step and body.
            self.flush(span, SC_NO);
            self.stmt_op(sid, jump(done, done));
            self.block = body_bb;
        }
        let cond = match kind {
            Loop::While(e, bind) => self.optional_value(e, bind.is_some()),
            Loop::Range(..) | Loop::Iter(..) => {
                let (sub, lo, hi) = match kind {
                    Loop::Range(lo, hi, ..) => (5, lo, hi),
                    Loop::Iter(iter, _, _) => (4, iter, SC_NO),
                    _ => unreachable!(),
                };
                let dst = self.temp();
                self.stmt_op(sid, op(SC_CALL).sub(sub).data(dst, lo, SC_NO).aux(hi));
                Lowered::unknown(dst)
            }
        };
        if let Loop::While(e, _) = kind {
            self.stmt_op(sid, cond.guard(e, body_bb, done));
        } else if !empty_iter {
            let enter = if self.c.range_nonempty(sid) == Some(false) { done } else { body_bb };
            let mut edge = jump(enter, done).data(SC_NO, cond.place, SC_NO);
            if enter != done && invs.is_empty()
                && let Stmt::ForRange { end, inclusive: false, .. } = *self.stmt_ref(sid).0
                && matches!(self.expr(end), Expr::Int(_) | Expr::Ident(_) | Expr::Field { .. })
                && let Some(p) = self.cfg.places.get(index as usize)
            {
                edge.aux = p.root;
                edge.flags = SC_RANGE_GUARD;
                self.point(Some(end), span, edge);
            } else {
                self.stmt_op(sid, edge);
            }
        }
        let cond = cond.place;
        self.block = body_bb;
        if let Loop::Iter(_, _, Some(index)) = kind { self.bind(index); }
        if let Loop::While(e, Some(name)) = kind {
            self.bind_opt(Some(name), e, cond);
        } else if let Loop::Iter(_, name, _) = kind {
            let ty = self.var_ty(sid);
            let p = self.bind(name);
            self.locals.push(Local { place: p, ty, stmt: sid, managed: false });
            self.stmt_op(sid, control::binding(p, cond, false));
        }
        self.flush(span, cond);
        if let Some(f) = filter {
            let v = self.test_value(f);
            let pass = self.cfg.new_block();
            let skip = self.cfg.new_block();
            self.flush(span, SC_NO);
            self.stmt_op(sid, v.guard(f, pass, skip));
            // Range indices and borrowed collection elements need no cleanup on a rejected item.
            self.block = skip;
            self.goto(head, None, span);
            self.block = pass;
        }
        // Clean up the body on both back edges. Keep the item until its post-check.
        let cont = if paired { self.cfg.new_block() } else { head };
        let cont_locals = if paired { self.locals.len() } else { mark.locals };
        self.loops.push(LoopMark { brk: done, cont, mark, cont_locals, temp_mark: self.temp_drops.len() });
        if paired { self.invariants(invs); }
        self.stmts(body);
        if paired {
            if !self.closed() { self.goto(cont, None, span); }
            self.block = cont;
            self.invariants(invs);
        }
        self.leave_scope(mark, span);
        if !self.closed() { self.goto(head, None, span); }
        self.loops.pop();
        self.block = done;
    }

    pub(super) fn jump_loop(&mut self, id: StmtId, brk: bool) {
        let Some(lp) = self.loops.last().copied() else { self.cfg.failed = true; return };
        let mark = if brk { lp.mark } else { Mark { locals: lp.cont_locals, ..lp.mark } };
        let span = self.stmt_ref(id).1;
        if self.cfg.cutover { self.pending_drops(span, SC_NO, lp.temp_mark); }
        self.cleanup(mark, None, span, SC_NO, true);
        let target = if brk { lp.brk } else { lp.cont };
        self.stmt_op(id, jump(target, target));
    }
}
