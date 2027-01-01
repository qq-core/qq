use crate::ast::{Arena, Expr, ExprId, StmtId, visit::Visit};
use crate::mir::lower::{LoopTarget, Lowerer, TailDest, Val};
use crate::mir::{BlockId, Inst, MBinOp, TRAP_INV, Term};
use crate::types::TyId;

// In indexed loops, `_` is readable. Avoid loading discarded elements.
struct LoopRead<'a> {
    arena: &'a Arena,
    locals: Vec<&'a str>,
    found: bool,
}

impl<'a> Visit<'a> for LoopRead<'a> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}

    fn expr(&mut self, id: ExprId) {
        if self.found || self.locals.contains(&"_") { return; }
        match self.arena.get_expr(id).0 {
            Expr::Ident(n) if n == "_" => self.found = true,
            e => self.children(e),
        }
    }
}

impl Lowerer<'_> {
    fn emit_invs(&mut self, invs: &[ExprId]) {
        if self.release { return; }
        for &inv in invs {
            let (ok_bb, fail_bb) = (self.new_block(), self.new_block());
            self.lower_cond_branch(inv, ok_bb, fail_bb);
            self.switch_to(fail_bb);
            self.at(self.c.program.arena.get_expr(inv).1, |l| l.emit(Inst::Trap { code: TRAP_INV }));
            self.terminate(Term::Unreachable);
            self.switch_to(ok_bb);
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn lower_loop_body(&mut self, body_bb: BlockId, cont_bb: BlockId, exit_bb: BlockId, invs: &[ExprId], filter: Option<ExprId>, body: &[StmtId], setup: impl FnOnce(&mut Self)) {
        self.switch_to(body_bb);
        let cd = self.cleanups.len();
        self.push_scope();
        setup(self);
        if let Some(fl) = filter {
            let run_bb = self.new_block();
            self.lower_cond_branch(fl, run_bb, cont_bb);
            self.switch_to(run_bb);
        }
        // A continued iteration keeps its binding alive until the postcondition.
        let checked = !self.release && !invs.is_empty();
        let post = if checked { self.new_block() } else { cont_bb };
        let cont_depth = if checked { self.cleanups.len() } else { cd };
        // Control transfers in an invariant use the enclosing loop.
        if checked { self.emit_invs(invs); }
        self.loops.push(LoopTarget { break_bb: exit_bb, cont_bb: post, break_depth: cd, cont_depth });
        if checked {
            self.lower_tail(body, TailDest::None);
            self.jump(post);
        } else {
            self.lower_stmts(body);
        }
        self.loops.pop();
        if checked {
            self.switch_to(post);
            self.emit_invs(invs);
        }
        self.finish_scope(cd);
        self.jump(cont_bb);
    }

    pub(super) fn lower_while(&mut self, bind: Option<(&str, Option<TyId>)>, cond: ExprId, invs: &[ExprId], body: &[StmtId]) {
        let (head_bb, body_bb, exit_bb) = (self.new_block(), self.new_block(), self.new_block());
        self.jump(head_bb);
        self.switch_to(head_bb);
        if bind.is_none() { self.emit_invs(invs); }
        let Some(bound) = self.lower_cond_or_bind(bind.is_some(), cond, body_bb, exit_bb) else { return };
        self.lower_loop_body(body_bb, head_bb, exit_bb, if bind.is_some() { invs } else { &[] }, None, body, |s| {
            if let Some((bval, bty)) = bound { s.bind_cond_var(cond, bind, bval, bty); }
        });
        self.switch_to(exit_bb);
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn lower_for_range(
        &mut self, sid: StmtId, var: &str, start: ExprId, end: ExprId, inclusive: bool,
        filter: Option<ExprId>, invs: &[ExprId], body: &[StmtId],
    ) {
        let span = self.span;
        let hint = self.c.stmt_var_ty.get(&sid).copied();
        let var_ty = hint.filter(|&t| self.c.types.is_int(t)).unwrap_or(self.c.types.u64_);
        let (st, et) = (self.c.ty_of(start), self.c.ty_of(end));
        let Some(sv) = self.lower_expr_ok(start).and_then(|v| self.coerce_ok(v, st, var_ty)) else { return };
        let Some(ev) = self.lower_expr_ok(end).and_then(|v| self.coerce_ok(v, et, var_ty)) else { return };

        self.push_scope();
        let ivar = self.bind_var_shadow(var, var_ty);
        self.write_var(ivar, sv, var_ty);
        let end_loc = self.copy_local(ev.as_scalar());
        let signed = self.c.types.is_signed(var_ty);
        let cmp = match (inclusive, signed) { (false, true) => MBinOp::LtS, (false, false) => MBinOp::LtU, (true, true) => MBinOp::LeS, (true, false) => MBinOp::LeU };
        let (body_bb, step_bb, exit_bb) = (self.new_block(), self.new_block(), self.new_block());
        // Unfiltered exclusive ranges check both endpoints, even when empty.
        // A filter limits pre/post checks to accepted iterations, as for collections.
        let per_item = inclusive || filter.is_some();
        let guard = (!per_item && !self.release && !invs.is_empty()).then(|| self.new_block());
        let first = if let Some(head) = guard {
            self.jump(head);
            self.switch_to(head);
            self.emit_invs(invs);
            self.read_var(ivar)
        } else { sv };
        self.debug_row(span);
        let enter = self.bin(cmp, first.as_scalar(), end_loc);
        self.branch(enter, body_bb, exit_bb);

        self.lower_loop_body(body_bb, step_bb, exit_bb, if per_item { invs } else { &[] }, filter, body, |_| {});

        self.switch_to(step_bb);
        self.debug_row(span);
        let cur_i = self.read_var(ivar).as_scalar();
        if inclusive {
            let inc_bb = self.new_block();
            let done = self.bin(if signed { MBinOp::GeS } else { MBinOp::GeU }, cur_i, end_loc);
            self.branch(done, exit_bb, inc_bb);
            self.switch_to(inc_bb);
            self.debug_row(span);
        }
        let one = self.const_u64(1);
        let next_i = self.bin(MBinOp::Add, cur_i, one);
        let next_i = self.normalize_scalar(next_i, var_ty);
        self.write_var(ivar, Val::Scalar(next_i), var_ty);
        if let Some(head) = guard {
            self.jump(head);
        } else if inclusive {
            self.jump(body_bb);
        } else {
            let more = self.bin(cmp, next_i, end_loc);
            self.branch(more, body_bb, exit_bb);
        }

        self.scopes.pop();
        self.switch_to(exit_bb);
    }

    pub(super) fn lower_for_iter(&mut self, vars: (Option<&str>, &str, Option<TyId>), iter: ExprId, filter: Option<ExprId>, invs: &[ExprId], body: &[StmtId]) {
        let span = self.span;
        let (idx_var, var, hint) = vars;
        let it = self.c.ty_of(iter);
        let elem_ty = self.c.vec_buf_elem(it).map(|x| x.2)
            .or_else(|| self.c.types.elem_ty(it))
            .or_else(|| hint.filter(|&t| t != self.c.types.error))
            .unwrap_or(self.c.types.u8_);
        let elem_sz = self.c.types.layout(elem_ty).size;
        let (base_ptr, len_loc) = self.lower_slice_parts(iter, it);
        if self.terminated {
            return;
        }
        let z = self.const_u64(0);
        let idx = self.copy_local(z);
        let (head_bb, body_bb) = (self.new_block(), self.new_block());
        let (step_bb, exit_bb) = (self.new_block(), self.new_block());
        self.jump(head_bb);
        self.switch_to(head_bb);
        self.debug_row(span);
        let cond = self.bin(MBinOp::LtU, idx, len_loc);
        self.branch(cond, body_bb, exit_bb);

        self.lower_loop_body(body_bb, step_bb, exit_bb, invs, filter, body, |s| {
            s.debug_row(span);
            let read = (idx_var == Some("_") || var == "_") && {
                let mut scan = LoopRead { arena: &s.c.program.arena, locals: Vec::new(), found: false };
                if let Some(f) = filter { scan.expr(f); }
                if !s.release { scan.list(invs); }
                scan.block(body);
                scan.found
            };
            if let Some(iv) = idx_var && (iv != "_" || read && var != "_") {
                let iloc = s.bind_var_shadow(iv, s.c.types.u64_);
                s.write_var(iloc, Val::Scalar(idx), s.c.types.u64_);
            }
            if var != "_" || read {
                let eaddr = s.elem_addr(base_ptr, idx, elem_sz);
                let ev = s.read_addr(eaddr, elem_ty);
                let vloc = s.bind_var_shadow(var, elem_ty);
                s.write_var(vloc, ev, elem_ty);
            }
        });

        self.switch_to(step_bb);
        self.debug_row(span);
        let one = self.const_u64(1);
        let ni = self.bin(MBinOp::Add, idx, one);
        self.emit(Inst::Copy(idx, ni));
        self.jump(head_bb);
        self.switch_to(exit_bb);
    }
}
