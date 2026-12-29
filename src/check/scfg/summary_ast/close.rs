//! Definite closes must occur on every branch and before every exit.
use super::*;
use crate::ast::{Arena, CatchArm};
use super::super::summary::{ClosePath, MUST_CLOSE};
use crate::types::FnId;

pub(super) mod stability;

#[derive(Default, Clone, Copy, PartialEq, Eq)]
pub(super) struct Closed {
    low: u64, high: Sources,
    // Direct closes can be undone by replacing the same owner before exit.
    pending: u64, pending_high: Sources,
}

impl Closed {
    pub(super) fn receiver(&mut self) { self.low |= 1; }

    pub(super) fn accumulate(&mut self, other: Self, origins: &mut Origins) {
        self.low |= other.low;
        self.high = origins.join(self.high, other.high);
        self.pending |= other.pending;
        self.pending_high = origins.join(self.pending_high, other.pending_high);
    }

    pub(super) fn intersect(self, other: Self, origins: &mut Origins) -> Self {
        Self {
            low: self.low & other.low, high: origins.intersect(self.high, other.high),
            pending: self.pending | other.pending, pending_high: origins.join(self.pending_high, other.pending_high),
        }
    }
}

#[derive(Default)]
pub(super) struct Flow {
    pub current: Closed,
    exits: Option<Closed>,
    param0_stable: Option<bool>,
}

impl Flow {
    fn at_exit(&self, origins: &mut Origins) -> Closed {
        match self.exits {
            Some(prior) => prior.intersect(self.current, origins),
            None => self.current,
        }
    }

    pub(super) fn exit(&mut self, origins: &mut Origins) {
        self.exits = Some(self.at_exit(origins));
    }
}

fn add(sum: &mut Summary, fid: u32, edge: ClosePath) {
    let row = &mut sum.close_paths[fid as usize];
    if !row.contains(&edge) { row.push(edge); row.sort_unstable(); }
}

impl Walk<'_> {
    pub(super) fn stable_param0(&mut self) -> bool {
        if let Some(stable) = self.close.param0_stable { return stable; }
        let stable = stability::stable(self, 1);
        self.close.param0_stable = Some(stable);
        stable
    }

    pub(super) fn failure_payload(&mut self, sid: StmtId) {
        if let Some(&value) = self.c.program.arena.fail_payloads.get(&sid) {
            self.expr(value);
        }
    }

    pub(super) fn guard(&mut self, sid: StmtId, cond: ExprId, action: &GuardAction) {
        self.expr(cond);
        let (value, returns) = match *action {
            GuardAction::Fail(_) => (self.c.program.arena.fail_payloads.get(&sid).copied(), false),
            GuardAction::Return(value) => (value, true),
            GuardAction::Break | GuardAction::Continue => return,
        };
        let continuing = self.close.current;
        // Keep effects from the exit without changing the surviving branch's bindings.
        let locals = value.map(|_| self.locals.snapshot());
        if let Some(value) = value {
            if returns {
                let result = self.payload(value, Some(self.sig.ret));
                self.returned(result);
            } else {
                self.expr(value);
            }
        }
        self.close.exit(&mut self.origins);
        self.close.current = continuing;
        if let Some(locals) = locals { self.locals.restore(locals); }
    }

    // Keep a direct close local to the current path until the function exits.
    // Other sources and projected pointers still record their possible effects immediately.
    pub(super) fn pending_close(&mut self, base: ExprId, source: Mask) -> bool {
        if !matches!(self.c.program.arena.get_expr(base).0, Expr::Ident(_)) { return false; }
        let Ty::Ptr { inner, .. } = *self.c.types.get(self.c.ty_of(base)) else { return false };
        if !self.facts.owns(inner) { return false; }
        {
            let mut slots = self.origins.slots(source.0, source.1, source.5);
            let Some((slot, false)) = slots.next() else { return false };
            if slots.next().is_some() || slot as usize > self.sig.params.len() || self.store_path(base, slot) != 0 { return false; }
        }
        let low = source.0 & !(1 << 63);
        let effect = Closed { low, high: source.5, pending: low, pending_high: source.5 };
        self.close.current.accumulate(effect, &mut self.origins);
        true
    }

    pub(super) fn restore_pointee(&mut self, target: ExprId) {
        if self.close.current == Closed::default() { return; }
        let Expr::Deref(base) = *self.c.program.arena.get_expr(target).0 else { return };
        let Some(ExprRes::Local(name)) = self.c.expr_res.get(&base) else { return };
        if !self.direct_param(base) || !self.facts.owns(self.c.ty_of(target)) { return; }
        let slot = if self.receiver_ident(base) { 0 }
            else if let Some(i) = self.sig.params.iter().position(|p| p.0 == *name) { i + 1 }
            else { return };
        // A replacement carrying loans has its own caller-side invalidation.
        if (slot != 0 && !stability::stable(self, slot))
            || !crate::check::safety_util::is_send_ty(&self.c.types, &self.c.program.modules, self.c.ty_of(target), &mut Vec::new()) { return; }
        let current = &mut self.close.current;
        if slot < 63 {
            current.low &= !(1 << slot);
            current.pending &= !(1 << slot);
        } else {
            current.high = self.origins.exclude(current.high, slot as u32);
            current.pending_high = self.origins.exclude(current.pending_high, slot as u32);
        }
    }

    pub(super) fn finish_closes(&mut self) {
        let closed = self.close.at_exit(&mut self.origins);
        let bits = closed.pending | if closed.pending_high == NONE { 0 } else { 1 << 63 };
        if bits != 0 {
            self.mark_bits(Mask { 0: bits, 5: closed.pending_high, ..EMPTY }, CLOSE);
            for (slot, _) in self.origins.slots(bits, 0, closed.pending_high) {
                add(self.sum, self.fid, ClosePath { slot, path: 0, callback: 0, arg: 0 });
            }
        }
        let mut low = closed.low;
        while low != 0 {
            let slot = low.trailing_zeros();
            // The receiver binding is immutable. Ordinary parameters need a separate stability proof.
            if (slot == 0 && self.receiver()) || stability::stable(self, slot as usize) {
                self.cur.must_close |= 1 << slot;
            }
            low &= low - 1;
        }
        // An implicit receiver has no operand from which to build a conditional close edge.
        if self.cur.close_p & 1 != 0 && self.cur.must_close & 1 == 0 && self.receiver()
            && !super::super::summary::is_close(self.sig)
        {
            add(self.sum, self.fid, ClosePath { slot: 0, path: 0, callback: 0, arg: 0 });
        }
        for &(slot, _) in self.origins.get(closed.high) {
            if stability::stable(self, slot as usize) { self.sum.slots.record(&mut self.cur, slot, MUST_CLOSE); }
        }
    }

    // Returning a wrapper by value does not transfer ownership of its pointer fields.
    pub(super) fn forward_closes(&mut self, fid: u32, input: u32, id: ExprId, m: Mask) {
        if self.sum.close_paths[fid as usize].is_empty() || (m.0 | m.1) == 0 { return; }
        for i in 0..self.sum.close_paths[fid as usize].len() {
            let e = self.sum.close_paths[fid as usize][i];
            if e.slot != input || e.callback != 0 || e.path == 0 { continue; }
            for (slot, arena) in self.origins.slots(m.0, m.1, m.5) {
                if arena || slot == 0 || slot as usize > self.sig.params.len() { continue; }
                let path = store::compose_path(self.store_path(id, slot), e.path);
                if path != super::super::ir::SC_NO { add(self.sum, self.fid, ClosePath { slot, path, ..e }); }
            }
        }
    }

    // A close through a field targets the selected owner. Keep its path and
    // the callback slot so each invocation can select its own close effects.
    pub(super) fn close_path(&mut self, id: ExprId, source: Mask, invoked: Mask, arg: u32, definite: bool) {
        let effect = self.close_path_effect(id, source, invoked, arg, definite);
        self.close.current.accumulate(effect, &mut self.origins);
    }

    pub(super) fn close_path_effect(&mut self, id: ExprId, source: Mask, invoked: Mask, arg: u32, definite: bool) -> Closed {
        let ty = self.c.ty_of(id);
        let mut closed = Closed::default();
        let expr = self.c.program.arena.get_expr(id).0;
        let pointer = matches!(self.c.types.get(ty), Ty::Ptr { .. });
        // An inline owner closes in place when selected through a caller's pointer.
        if !(pointer || matches!(expr, Expr::Field { .. }) && self.facts.owns(ty)) { return closed; }
        let callback = if invoked.0.is_power_of_two() && invoked.0 < 1 << 63 { invoked.0.trailing_zeros() } else { 0 };
        let arg = if callback == 0 { 0 } else { arg };
        let mut wide = None;
        for (slot, arena) in self.origins.slots(source.0, source.1, source.5) {
            if arena || slot as usize > self.sig.params.len() { continue; }
            // Only a pointer anchored to the receiver itself can alias its whole storage.
            let formal = if slot != 0 { self.sig.params[slot as usize - 1].1 }
                else if self.receiver_ident(id) || source.3 & (1 << 63) != 0
                    && (self.sig.recv.is_some_and(|s| self.c.types.struct_id_of(ty) == Some((s, true)))
                        || self.sig.recv_enum.is_some_and(|e| self.c.types.enum_id_of(ty) == Some((e, true)))) { ty }
                else { continue };
            let mut path = self.store_path(id, slot);
            if !pointer && (!matches!(self.c.types.get(formal), Ty::Ptr { .. }) || path == 0) { continue; }
            if path == 0 && definite {
                if slot < 63 { closed.low |= 1 << slot; }
                else { wide = Some(slot); }
            }
            if path == super::super::ir::SC_NO && pointer && source.9 != 0 && self.c.types.enum_id_of(formal).is_some() {
                let mut fields = source.9;
                while fields != 0 {
                    let path = fields.trailing_zeros() + 1;
                    add(self.sum, self.fid, ClosePath { slot, path, callback, arg });
                    fields &= fields - 1;
                }
                continue;
            }
            if path == super::super::ir::SC_NO {
                // A joined pointer can select any incoming owner without closing all of them.
                if formal != ty || !matches!(expr, Expr::Ident(_) | Expr::IfExpr { .. } | Expr::MatchExpr { .. }
                    | Expr::Trust { .. } | Expr::Coalesce { .. } | Expr::Catch { .. }) { continue; }
                // Callers forward whole-slot effects via close_p. Keep callback selection on the edge.
                if invoked.0 == 0 {
                    self.cur.close_p |= super::super::ir::slot_bit(slot as usize);
                    if slot >= 63 { self.sum.slots.record(&mut self.cur, slot, CLOSE); }
                }
                path = 0;
            }
            add(self.sum, self.fid, ClosePath { slot, path, callback, arg });
        }
        // Only the parameter named by this expression can have a direct path.
        if let Some(slot) = wide {
            closed.high = self.origins.param(slot as usize);
        }
        closed
    }
}

const CATCH_PROOF_BUDGET: usize = 128;

fn proof_step(budget: &mut usize) -> bool {
    if *budget == 0 { return false; }
    *budget -= 1;
    true
}

fn simple_value(a: &Arena, id: ExprId, budget: &mut usize) -> bool {
    if !proof_step(budget) { return false; }
    let mut simple = |id| simple_value(a, id, budget);
    match a.get_expr(id).0 {
        Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::None
        | Expr::Ident(_) | Expr::DotIdent(_) => true,
        Expr::Unary { inner, .. } | Expr::Cast { inner, .. } | Expr::Deref(inner) | Expr::AddrOf(inner)
        | Expr::Field { base: inner, .. } | Expr::GenericRef { base: inner, .. } => simple(*inner),
        Expr::Binary { lhs, rhs, .. } => simple(*lhs) && simple(*rhs),
        Expr::StructLit { fields, .. } => fields.iter().all(|f| simple(f.value)),
        _ => false,
    }
}

fn simple_call(c: &Checked, id: ExprId, budget: &mut usize) -> Option<FnId> {
    let a = &c.program.arena;
    let Expr::Call { callee, args, .. } = a.get_expr(id).0 else { return None };
    let (fid, operand) = match c.expr_res.get(&id)? {
        ExprRes::Fn(fid) => (*fid, *callee),
        ExprRes::MethodCall { func, recv } => (*func, *recv),
        _ => return None,
    };
    // A default operand may itself carry control flow in the caller.
    (c.fns.get(fid.0 as usize)?.params.len() == args.len() && simple_value(a, operand, budget)
        && args.iter().all(|arg| simple_value(a, arg.value, budget))).then_some(fid)
}

// None leaves the proof open. Some(false) permits the sequence to continue.
// Check every branch before allowing a later explicit failure to certify the body.
fn failing_body(a: &Arena, body: &[StmtId], budget: &mut usize) -> Option<bool> {
    for &sid in body {
        if !proof_step(budget) { return None; }
        match a.get_stmt(sid).0 {
            Stmt::Fail(_) if a.fail_payloads.get(&sid).is_none_or(|&v| simple_value(a, v, budget)) => return Some(true),
            Stmt::If { cond, then_body, elifs, else_body, .. } if simple_value(a, *cond, budget) => {
                let mut fail = failing_body(a, then_body, budget)?;
                for (_, e, body) in elifs {
                    if !simple_value(a, *e, budget) { return None; }
                    fail &= failing_body(a, body, budget)?;
                }
                if fail & failing_body(a, else_body, budget)? { return Some(true); }
            }
            Stmt::Expr(e) if simple_value(a, *e, budget) => {}
            Stmt::DeclVar { value, .. } if value.is_none_or(|v| simple_value(a, v, budget)) => {}
            Stmt::Assign { target, value, .. } if simple_value(a, *target, budget) && simple_value(a, *value, budget) => {}
            _ => return None,
        }
    }
    Some(false)
}

// Only ordinary straight-line handler operations establish a definite close here.
fn linear_handler(c: &Checked, arm: &CatchArm, budget: &mut usize) -> bool {
    let a = &c.program.arena;
    arm.body.iter().all(|&sid| match *a.get_stmt(sid).0 {
        Stmt::Expr(e) => simple_value(a, e, budget) || (!c.expr_err.contains_key(&e) && simple_call(c, e, budget).is_some_and(|fid| {
            c.fn_bodies.get(fid.0 as usize).is_some_and(|(id, _, reqs, ensures, _)| {
                *id == fid && reqs.is_empty() && ensures.is_empty()
            })
        })),
        _ => false,
    })
}

// A bounded source proof avoids scanning unrelated bodies in the summary builder.
fn catch_always_handles(c: &Checked, inner: ExprId, arms: &[CatchArm]) -> bool {
    if !c.expr_err.contains_key(&inner) { return false; }
    let mut budget = CATCH_PROOF_BUDGET;
    let Some(fid) = simple_call(c, inner, &mut budget) else { return false };
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    fid == *id && c.fns[fid.0 as usize].fallible && reqs.is_empty() && ensures.is_empty()
        && failing_body(&c.program.arena, body, &mut budget) == Some(true)
        && arms.iter().all(|arm| linear_handler(c, arm, &mut budget))
}

fn requirement_value(c: &Checked, e: ExprId, budget: &mut usize) -> bool {
    simple_value(&c.program.arena, e, budget) || (!c.expr_err.contains_key(&e) && simple_call(c, e, budget).is_some())
}

fn requirement_body(c: &Checked, body: &[StmtId], budget: &mut usize) -> bool {
    body.iter().all(|&sid| proof_step(budget) && match *c.program.arena.get_stmt(sid).0 {
        Stmt::Expr(e) | Stmt::Return(Some(e)) => requirement_value(c, e, budget),
        Stmt::Return(None) => true,
        _ => false,
    })
}

fn requirement_shape(c: &Checked, id: ExprId) -> bool {
    let mut budget = CATCH_PROOF_BUDGET;
    if requirement_value(c, id, &mut budget) { return true; }
    let Expr::IfExpr { cond_bind: None, cond, then_body, elifs, else_body } = c.program.arena.get_expr(id).0 else { return false };
    requirement_value(c, *cond, &mut budget) && requirement_body(c, then_body, &mut budget)
        && elifs.iter().all(|(bind, cond, body)| bind.is_none()
            && requirement_value(c, *cond, &mut budget) && requirement_body(c, body, &mut budget))
        && requirement_body(c, else_body, &mut budget)
}

impl Walk<'_> {
    pub(super) fn requirements(&mut self) {
        let Some((fid, _, requirements, _, _)) = self.c.fn_bodies.get(self.fid as usize) else { return };
        if *fid != self.sig.id { return; }
        for &req in requirements {
            // An unchecked build can reach the body without running the requirement.
            if requirement_shape(self.c, req) { self.expr(req); }
            else { self.close.exit(&mut self.origins); }
            self.close.current = self.close.current.intersect(Closed::default(), &mut self.origins);
        }
    }

    pub(super) fn try_operand(&mut self, id: ExprId, inner: ExprId) -> Mask {
        let value = self.expr(inner);
        if self.c.expr_err.contains_key(&inner) || matches!(self.c.expr_res.get(&id), Some(ExprRes::OptTry)) {
            self.close.exit(&mut self.origins);
        }
        value
    }

    pub(super) fn binary_masks(&mut self, lhs: ExprId, rhs: ExprId, optional_rhs: bool) -> Mask {
        let left = self.expr(lhs);
        let skipped = self.close.current;
        let right = self.expr(rhs);
        if optional_rhs { self.close.current = skipped.intersect(self.close.current, &mut self.origins); }
        join(left, right, &mut self.origins)
    }

    pub(super) fn caught(&mut self, id: ExprId, inner: ExprId, arms: &[CatchArm], propagate: bool) -> Mask {
        let mut result = self.expr(inner);
        let entry = self.close.current;
        if propagate && !arms.iter().any(|arm| arm.tags.is_empty())
            && self.c.expr_err.get(&inner).is_some_and(|tags| {
                tags.is_empty() || tags.iter().any(|tag| !arms.iter().any(|arm| arm.tags.contains(tag)))
            }) {
            self.close.exit(&mut self.origins);
        }
        let can_succeed = !catch_always_handles(self.c, inner, arms);
        let mut continuing = can_succeed.then_some(entry);
        for arm in arms {
            self.close.current = entry;
            let value = self.scoped(&arm.body, Some(self.c.ty_of(id)), arm.bind.iter().cloned(), EMPTY);
            result = join(result, value, &mut self.origins);
            let current = self.close.current;
            continuing = Some(continuing.map_or(current, |prior| prior.intersect(current, &mut self.origins)));
        }
        self.close.current = continuing.unwrap_or(entry);
        result
    }
}
