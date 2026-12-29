//! Transfer definite closes and mutable pointer bindings across branches.
use super::super::safety_util::match_is_exhaustive;
use super::*;

pub(super) type Bindings<'a> = Vec<(&'a str, u64)>;

struct Branch<'a> {
    closed: u64,
    bindings: Bindings<'a>,
    pending: Option<Vec<DeferredClose>>,
    shared_pending: u64,
}

impl<'a> Branch<'a> {
    fn exit_mask(&self) -> u64 {
        self.closed | self.pending.as_deref().map_or(self.shared_pending, pending_mask)
    }

    fn meet(&mut self, p: &Proof<'a, '_>) {
        self.closed &= p.closed;
        merge_bindings(&mut self.bindings, &p.names);
        let Some(pending) = &mut self.pending else { return; };
        let active = &p.deferred[p.defer_base..];
        // Branch-local defers have already popped. Each remaining slot is the
        // same scheduled cleanup, with only its guaranteed owners changing.
        debug_assert_eq!(pending.len(), active.len());
        for ((roots, late), (other, other_late)) in pending.iter_mut().zip(active) {
            debug_assert_eq!(late, other_late);
            *roots &= other;
        }
    }

    fn apply(self, p: &mut Proof<'a, '_>) {
        p.closed = self.closed;
        p.names = self.bindings;
        p.restore_pending(self.pending.as_deref());
        p.div = false;
    }
}

fn merge_bindings(left: &mut Bindings<'_>, right: &Bindings<'_>) {
    for (left, right) in left.iter_mut().zip(right) {
        // A binding with no known root may point outside the tracked owners.
        left.1 = match (left.1, right.1) {
            (0, 0) => 0,
            (0, _) | (_, 0) => !0,
            (a, b) => a | b,
        };
    }
}

#[derive(Default)]
struct Continuing<'a>(Option<Branch<'a>>);

impl<'a> Continuing<'a> {
    fn add(&mut self, p: &Proof<'a, '_>) {
        if p.div { return; }
        if let Some(joined) = &mut self.0 { joined.meet(p); }
        else { self.0 = Some(p.snapshot()); }
    }

    fn apply(self, p: &mut Proof<'a, '_>) {
        if let Some(joined) = self.0 { joined.apply(p); }
        else { p.div = true; }
    }
}

impl<'a> Proof<'a, '_> {
    fn snapshot(&self) -> Branch<'a> {
        Branch {
            closed: self.closed,
            bindings: self.names.clone(),
            // Loops and partially ordered operands retain possible invalidations
            // across the entire transfer. Capture their mask for return paths.
            pending: self.isolate_pending().then(|| self.deferred[self.defer_base..].to_vec()),
            shared_pending: self.defer_mask,
        }
    }

    fn restore_pending(&mut self, pending: Option<&[DeferredClose]>) {
        if let Some(pending) = pending {
            self.deferred[self.defer_base..].copy_from_slice(pending);
            self.refresh_pending();
        }
    }

    fn restore(&mut self, entry: &Branch<'a>) {
        self.closed = entry.closed;
        self.div = false;
        self.names.clone_from(&entry.bindings);
        self.restore_pending(entry.pending.as_deref());
    }

    fn branch(&mut self, body: &'a [StmtId], entry: &Branch<'a>, joined: &mut Continuing<'a>,
        bindings: impl IntoIterator<Item = &'a str>) {
        self.restore(entry);
        let mark = self.names.len();
        for n in bindings { self.declare(n, 0); }
        self.block(body);
        self.names.truncate(mark);
        joined.add(self);
    }

    pub(super) fn choices(&mut self, bind: Option<&'a str>, cond: ExprId, body: &'a [StmtId],
        elifs: &'a [(Option<String>, ExprId, Vec<StmtId>)], tail: &'a [StmtId]) {
        self.expr(cond);
        if self.div { return; }
        let mut rest = self.snapshot();
        let mut joined = Continuing::default();
        self.branch(body, &rest, &mut joined, bind);
        for (name, e, stmts) in elifs {
            self.restore(&rest);
            self.expr(*e);
            if self.div { joined.apply(self); return; }
            rest = self.snapshot();
            self.branch(stmts, &rest, &mut joined, name.as_deref());
        }
        self.branch(tail, &rest, &mut joined, None);
        joined.apply(self);
    }

    pub(super) fn arms(&mut self, scrut: ExprId, arms: &'a [MatchArm]) {
        self.expr(scrut);
        if self.div { return; }
        let base = self.snapshot();
        let ty = self.c.expr_ty[scrut.0 as usize];
        let exhaustive = ty != NO_TY && match_is_exhaustive(&self.c.types, ty, arms);
        let mut joined = Continuing::default();
        if !exhaustive { joined.add(self); }
        for a in arms {
            let p = match &a.pat { Pattern::Or(ps) => ps.first(), p => Some(p) };
            let names = match p { Some(Pattern::Variant { binds, .. }) => binds.as_slice(), _ => &[] };
            self.branch(&a.body, &base, &mut joined, names.iter().map(String::as_str));
        }
        joined.apply(self);
    }

    pub(super) fn guard(&mut self, sid: StmtId, cond: ExprId, action: &GuardAction) {
        self.expr(cond);
        if self.div || !matches!(action, GuardAction::Return(_) | GuardAction::Fail(_)) { return; }
        let entry = self.snapshot();
        if let GuardAction::Return(Some(e)) = action {
            self.expr(*e);
        } else if let Some(&e) = self.arena.fail_payloads.get(&sid) {
            self.expr(e);
        }
        if !self.div { self.exit(self.closed); }
        self.restore(&entry);
    }

    pub(super) fn loop_path(&mut self, binders: impl IntoIterator<Item = &'a str>,
        filter: Option<ExprId>, body: &'a [StmtId]) {
        if self.div { return; }
        let mark = self.names.len();
        let before = self.closed;
        let varying = std::mem::replace(&mut self.varying, true);
        for name in binders { self.declare(name, 0); }
        if let Some(e) = filter { self.expr(e); }
        self.block(body);
        self.names.truncate(mark);
        self.closed = before;
        self.div = false;
        self.varying = varying;
    }

    fn write_origin(&self, id: ExprId, indirect: bool) -> u64 {
        let id = peel_casts(self.arena, id);
        let expr = self.arena.get_expr(id).0;
        if indirect {
            if let Expr::AddrOf(target) = expr { return self.write_origin(*target, false); }
            let roots = self.roots(id);
            return if roots == 0 { !0 } else { roots };
        }
        match expr {
            Expr::Deref(p) => self.write_origin(*p, true),
            Expr::Field { base, .. } | Expr::Index { base, .. } => self.write_origin(*base,
                self.c.is_ty(*base, |ty| matches!(ty, Ty::Ptr { .. } | Ty::Slice { .. }))),
            Expr::Ident(_) => match self.c.expr_res.get(&id) {
                Some(ExprRes::SelfField(..)) => 1,
                Some(ExprRes::WithField(name, ..)) => self.names.iter().rev()
                    .find(|(n, _)| *n == name).map_or(!0, |(_, roots)| *roots),
                _ => 0,
            },
            Expr::Try(inner) => self.write_origin(*inner, false),
            _ => !0,
        }
    }

    fn write_roots(&self, target: ExprId, op: AssignOp) -> u64 {
        if !matches!(op, AssignOp::Set | AssignOp::QQ) { return 0; }
        let ty = self.c.expr_ty[target.0 as usize];
        if ty == NO_TY { return 0; }
        let types = &self.c.types;
        if self.sum.is_owning_ty(types, ty) || matches!(types.get(types.unwrap_opts(ty)), Ty::Ptr { .. }) {
            self.write_origin(target, false)
        } else { 0 }
    }

    fn write_local(&mut self, target: ExprId, op: AssignOp, value: ExprId) -> bool {
        let Expr::Ident(name) = self.arena.get_expr(target).0 else { return false; };
        if !self.c.is_local_expr(target) { return false; }
        let roots = if matches!(op, AssignOp::Set | AssignOp::QQ) { self.roots(value) } else { 0 };
        self.rebind(name, roots);
        true
    }

    fn join_skipped(&mut self, mut skip: Branch<'a>) {
        if !self.div { skip.meet(self); }
        skip.apply(self);
    }

    pub(super) fn lazy_rhs(&mut self, lhs: ExprId, rhs: ExprId) {
        self.expr(lhs);
        if self.div { return; }
        // Exits in the right operand see cleanup already done by the left.
        let skip = self.snapshot();
        self.expr(rhs);
        self.join_skipped(skip);
    }

    pub(super) fn comparisons(&mut self, mut ids: impl Iterator<Item = ExprId>) {
        let before = self.closed;
        for id in ids.by_ref().take(2) { self.expr(id); }
        if self.div { return; }
        // A comparison can skip any later operand. Only the first pair is required.
        let varying = std::mem::replace(&mut self.varying, true);
        let skip = self.snapshot();
        for id in ids { self.expr(id); }
        self.join_skipped(skip);
        self.varying = varying;
        self.closed &= before;
    }

    pub(super) fn assign(&mut self, target: ExprId, op: AssignOp, value: ExprId) {
        let indirect = indirect_target(self.arena, target);
        let conditional = op == AssignOp::QQ;
        if conditional || target_first(self.arena, indirect) {
            self.expr(target);
            if self.div { return; }
            let reserved = self.write_roots(target, op);
            let skip = conditional.then(|| self.snapshot());
            self.expr(value);
            if !self.div && !self.write_local(target, op, value) {
                // A late address can be recomputed on the assignment branch of ??=.
                self.lost |= reserved | if conditional { self.write_roots(target, op) } else { 0 };
            }
            if let Some(skip) = skip { self.join_skipped(skip); }
            return;
        }
        if indirect.is_none() {
            self.expr(value);
            if !self.div && !self.write_local(target, op, value) {
                self.expr(target);
                if !self.div { self.lost |= self.write_roots(target, op); }
            }
            return;
        }
        // Backends can evaluate these operands in either order. An early exit
        // in one cannot rely on cleanup in the other.
        // Keep possible pending invalidations from both operand orders.
        let entry_closed = self.closed;
        let entry_names = self.names.clone();
        let varying = std::mem::replace(&mut self.varying, true);
        self.expr(target);
        let dest_div = self.div;
        let reserved = self.write_roots(target, op);
        let dest_closed = std::mem::replace(&mut self.closed, entry_closed);
        let dest_names = std::mem::replace(&mut self.names, entry_names);
        self.div = false;
        self.expr(value);
        self.varying = varying;
        self.div |= dest_div;
        if !self.div {
            self.lost |= reserved | self.write_roots(target, op);
            self.closed |= dest_closed;
            merge_bindings(&mut self.names, &dest_names);
        }
    }

    // Only a call that reaches dispatch can return an error to its handler.
    // Both call results get the same all-exit cleanup summary.
    fn result(&mut self, id: ExprId) -> Option<Branch<'a>> {
        let (inner, arms, propagate) = match self.arena.get_expr(id).0 {
            Expr::Call { callee, args, .. } => {
                self.call(id, *callee, args);
                return (!self.div && self.c.expr_has_err[id.0 as usize]).then(|| self.snapshot());
            }
            Expr::Catch { inner, arms, propagate } => (inner, arms, propagate),
            _ => { self.expr(id); return None; }
        };
        let error = self.result(*inner)?;
        let remaining = self.c.catch_has_unhandled(*inner, arms);
        if remaining && *propagate { self.exits &= error.exit_mask(); }
        let mut joined = Continuing::default();
        joined.add(self);
        for arm in arms {
            self.branch(&arm.body, &error, &mut joined, arm.bind.as_deref());
        }
        joined.apply(self);
        (remaining && !*propagate).then_some(error)
    }

    pub(super) fn try_result(&mut self, id: ExprId, inner: ExprId) {
        if let Some(error) = self.result(inner) { self.exits &= error.exit_mask(); }
        if !self.div && matches!(self.c.expr_res.get(&id), Some(ExprRes::OptTry)) { self.exit(self.closed); }
    }

    pub(super) fn caught_result(&mut self, id: ExprId) {
        if let Some(error) = self.result(id) {
            let mut joined = Continuing::default();
            joined.add(self);
            self.restore(&error);
            joined.add(self);
            joined.apply(self);
        }
    }
}
