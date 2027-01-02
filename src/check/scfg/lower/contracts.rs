//! Function predicates run in the declaring scope, before the exit's defers.
use super::*;

impl<'a> Walker<'a> {
    pub(in crate::check::scfg) fn contract_clauses(
        c: &'a Checked, id: crate::types::FnId,
    ) -> Option<(&'a [ExprId], &'a [ExprId])> {
        let (fid, _, reqs, ens, _) = c.fn_bodies.get(id.0 as usize)?;
        (*fid == id && (!reqs.is_empty() || !ens.is_empty())).then_some((reqs, ens))
    }

    pub(super) fn requirements(&mut self) {
        let Some(sig) = self.sig else { return };
        let Some((reqs, ens)) = Self::contract_clauses(self.c, sig.id) else { return };
        for (i, &(_, ty, _)) in self.params().iter().enumerate() {
            if self.facts.owns(ty) {
                let key = ((SC_ROOT_PARAM as u64) << 56) | (i as u64 + 1);
                self.cfg.contract_inputs.push((key, ty));
            }
        }
        if !ens.is_empty() {
            self.contract_scope = Some(ContractScope {
                ensures: ens, bindings: self.bindings.len(), result: SC_NO, active: None,
            });
        }
        self.predicates(reqs, SC_NO);
    }

    fn predicates(&mut self, clauses: &[ExprId], result: u32) {
        let prior = std::mem::replace(&mut self.in_contract, true);
        for &id in clauses {
            if self.closed() { break; }
            self.condition(id);
            if self.closed() { break; }
            self.flush(self.span(id), SC_NO);
            if result != SC_NO && self.facts.owns(self.ret) {
                // A successful predicate must leave the pending owner available.
                let read = op(SC_COPY).sub(SC_COPY_RESULT).data(SC_NO, result, result).targets(self.ret.0, 0);
                self.point(None, self.span(id), read);
            }
        }
        self.in_contract = prior;
    }

    // Advance the postcondition scope only after each outer declaration has completed.
    pub(super) fn body_prefix(&mut self, body: &'a [StmtId]) {
        if self.contract_scope.is_none() { return self.sequence(body); }
        for &id in body {
            if self.closed() { break; }
            self.stmt(id, None);
            if let Some(scope) = &mut self.contract_scope { scope.bindings = self.bindings.len(); }
        }
    }

    // Requirement temporaries remain owned by their clause on an early return.
    fn body_inputs(&mut self) {
        for local in &self.locals {
            if !self.facts.owns(local.ty) { continue; }
            let Some(place) = self.cfg.places.get(local.place as usize) else { continue };
            if place.root_kind != SC_ROOT_LOCAL || !self.bindings.iter().any(|&(_, id)| id == place.root) {
                continue;
            }
            let key = solve::place_key(&self.cfg, local.place);
            let input = (key, local.ty);
            if !self.cfg.contract_inputs.contains(&input) { self.cfg.contract_inputs.push(input); }
        }
    }

    fn contract_trust(&mut self, direction: u8) {
        let depth = self.defers.iter().filter(|d| d.stmt.0 == SC_NO).count();
        for _ in 0..depth { self.point(None, self.source_span, op(SC_TRUST).sub(direction)); }
    }

    pub(super) fn success(&mut self, value: u32, implicit: bool) -> u32 {
        let Some(mut scope) = self.contract_scope else { return value };
        if self.closed() || scope.active.is_some()
            || self.cfg.blocks[self.block as usize].first_live == SC_NO
            || implicit && self.sig.is_some_and(|s| self.c.drops.implicit.postcondition_exits.contains(&s.id))
        {
            return value;
        }
        // An outer pointer can still refer to an owner in the returning block.
        if !self.in_contract { self.body_inputs(); }
        let nested = self.bindings.split_off(scope.bindings);
        let mark = self.mark();
        if self.ret != self.c.types.void {
            // All copies of a predicate share expression IDs and the same result root.
            if scope.result == SC_NO {
                scope.result = self.bind("ret");
            } else {
                self.bindings.push(("ret", self.cfg.places[scope.result as usize].root));
            }
            let kind = if value == SC_NO { SC_ASSIGN } else { SC_COPY };
            self.point(None, self.source_span, op(kind).data(scope.result, value, SC_NO));
            if self.facts.owns(self.ret) {
                // Error propagation from a predicate drops the tentative result.
                self.locals.push(Local { place: scope.result, ty: self.ret, stmt: StmtId(SC_NO), managed: false });
            }
        }
        scope.active = Some((mark, self.in_contract));
        self.contract_scope = Some(scope);
        self.contract_trust(SC_TRUST_EXIT);
        // This edge has already finished earlier operands. A sibling still needs them.
        let pending = std::mem::take(&mut self.temp_drops);
        let base = std::mem::take(&mut self.temp_base);
        self.predicates(scope.ensures, scope.result);
        self.temp_base = base;
        self.temp_drops = pending;
        self.contract_trust(SC_TRUST_ENTER);
        self.locals.truncate(mark.locals);
        self.bindings.truncate(mark.bindings);
        self.bindings.extend(nested);
        scope.active = None;
        self.contract_scope = Some(scope);
        scope.result
    }

    // An error from an ens clause cleans up the clause before resuming the
    // original trust regions for the function's deferred statements.
    pub(super) fn exit_cleanup(&mut self, origin: Option<ExprId>, span: Span, skip: u32, restore: bool) {
        let Some((mark, requirement)) = self.contract_scope.and_then(|s| s.active) else {
            // A return inside a requirement has only the requirement's own defers.
            return self.cleanup(Mark::default(), origin, span, skip, restore);
        };
        self.cleanup(mark, origin, span, skip, true);
        let defers = self.defers.split_off(mark.defers);
        let locals = self.locals.split_off(mark.locals);
        self.contract_trust(SC_TRUST_ENTER);
        // An early return from a requirement still has that clause's defers.
        let scope = self.contract_scope.take();
        self.in_contract = requirement;
        self.cleanup(Mark::default(), origin, span, skip, true);
        self.in_contract = true;
        self.contract_scope = scope;
        self.locals.extend(locals);
        self.defers.extend(defers);
    }

    pub(super) fn propagate(&mut self, block: u32, id: ExprId, operand: u32) {
        let optional = self.cfg.cutover && self.sig.is_some_and(|sig| !sig.is_test)
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::OptTry));
        let mut result = SC_NO;
        if optional || self.contract_scope.is_some_and(|s| s.active.is_some()) {
            self.block = block;
            let span = self.span(id);
            self.pending_drops(span, operand, 0);
            if optional { result = self.success(SC_NO, false); }
            if self.closed() { return; }
            self.exit_cleanup(Some(id), span, SC_NO, true);
        } else {
            self.failed_operand(block, id, operand);
        }
        let exit = op(SC_EXIT).sub(SC_RETURN).data(SC_NO, result, SC_NO).targets(SC_NO, 0).flag(!optional);
        self.expr_op(id, exit);
    }
}
