//! A may-close summary invalidates views. Only a whole owner closed on every
//! returning path, including propagated errors, can disarm caller cleanup.
use super::collect::Checker;
use super::fx::NO_TY;
use super::safety_sum::SafetySummaries;
use super::safety_util::{indirect_target, peel_casts, target_first};
use super::*;
use std::cell::Cell;

mod flow;
use flow::Bindings;

impl Checker<'_> {
    pub(super) fn try_can_exit(&self, id: ExprId, inner: ExprId) -> bool {
        self.expr_has_err[inner.0 as usize] || matches!(self.expr_res.get(&id), Some(ExprRes::OptTry))
    }

    pub(super) fn catch_has_unhandled(&self, inner: ExprId, arms: &[CatchArm]) -> bool {
        self.expr_err.get(&inner).is_some_and(|tags| {
            !arms.iter().any(|a| a.tags.is_empty())
                && (tags.is_empty() || tags.iter().any(|tag| !arms.iter().any(|a| a.tags.contains(tag))))
        })
    }

    pub(super) fn compute_must_close_args(&self, arena: &Arena, sum: &mut SafetySummaries) {
        let may = &sum.fn_closes_arg;
        let mut work = Vec::new();
        let mut queued = vec![false; may.len()];
        for (i, f) in self.fns.iter().enumerate() {
            if may[i] == 0 { continue; }
            if self.drops.helpers.contains_key(&f.id)
                || (f.name == "close" && f.params.is_empty() && (f.recv.is_some() || f.recv_enum.is_some()))
            {
                sum.fn_must_close_arg[i] = u64::from(self.invalid_close(f.id).is_none());
            } else {
                queued[i] = true;
                work.push(i);
            }
        }
        // Start with direct hooks. A recursive cycle cannot prove itself.
        while let Some(i) = work.pop() {
            queued[i] = false;
            let f = &self.fns[i];
            let deferred_rebind = Cell::new(false);
            let proof = |isolate_pending| {
                let mut p = Proof {
                    c: self, arena, sum, names: Vec::new(), closed: 0, exits: !0, lost: 0,
                    deferred: Vec::new(), defer_base: 0, defer_mask: 0, rebound: 0,
                    div: false, prefix: false, rebind: false, uncertain: false, varying: false,
                    deferred_rebind: &deferred_rebind, isolate_pending,
                };
                if f.recv.is_some() || f.recv_enum.is_some() { p.names.push(("self", 1)); }
                for (k, (name, ty, _)) in f.params.iter().enumerate() {
                    // The may-close summary coalesces overflow parameters at bit 63.
                    let precise = k < 62 || (k == 62 && f.params.len() == 63);
                    let roots = if precise && *ty != NO_TY
                        && matches!(self.types.get(*ty), Ty::Ptr { is_const: false, .. })
                    {
                        1 << (k + 1)
                    } else { 0 };
                    p.declare(name, roots);
                }
                p
            };
            let p = proof(true);
            if p.names.iter().all(|(_, roots)| *roots == 0) { continue; }
            let (_, _, reqs, _, body) = &self.fn_bodies[i];
            let mut bits = p.must_closes(reqs, body) & may[i];
            if bits != 0 && deferred_rebind.get() {
                // Scope exit does not replay a deferred write to a local binding.
                // Retain the conservative proof when cleanup can reassign one.
                bits &= proof(false).must_closes(reqs, body);
            }
            if bits & !sum.fn_must_close_arg[i] == 0 { continue; }
            sum.fn_must_close_arg[i] |= bits;
            for &caller in &self.callers[i] {
                let j = caller as usize;
                if !queued[j] && sum.fn_must_close_arg[j] != may[j] { work.push(j); queued[j] = true; }
            }
        }
    }
}

type DeferredClose = (u64, bool);

fn pending_mask(closes: &[DeferredClose]) -> u64 {
    closes.iter().fold(0, |all, (bits, _)| all | bits)
}

#[derive(Clone)]
struct Proof<'a, 's> {
    c: &'a Checker<'s>,
    arena: &'a Arena,
    sum: &'a SafetySummaries,
    names: Bindings<'a>,
    closed: u64,   // Definitely closed on paths still executing this block.
    exits: u64,  // Intersection at normal and error returns.
    lost: u64,   // A write or escaped address can invalidate an owner proof.
    deferred: Vec<DeferredClose>,
    defer_base: usize,
    defer_mask: u64,
    rebound: u64,
    div: bool,   // No path can continue evaluating the current block.
    prefix: bool,
    rebind: bool,
    uncertain: bool,
    varying: bool,
    deferred_rebind: &'a Cell<bool>,
    isolate_pending: bool,
}

impl<'a> Proof<'a, '_> {
    fn isolate_pending(&self) -> bool {
        self.isolate_pending && !self.varying && self.defer_base < self.deferred.len()
    }

    fn completed(&self) -> u64 {
        (if self.div { !0 } else { self.closed }) & self.exits & !self.lost
    }

    fn checked_prefix(&mut self, reqs: &[ExprId]) {
        for &req in reqs { self.expr(req); }
    }

    fn must_closes(mut self, reqs: &[ExprId], body: &'a [StmtId]) -> u64 {
        if reqs.is_empty() { self.block(body); return self.completed(); }
        // Checked builds can return from requirements. Unchecked builds enter the body directly.
        let mut unchecked = self.clone();
        unchecked.block(body);
        let unchecked = unchecked.completed();
        if unchecked == 0 { return 0; }
        let mut checked = self.clone();
        checked.prefix = true;
        checked.checked_prefix(reqs);
        if !(checked.rebind && checked.uncertain) && (checked.div || checked.names == self.names) {
            return unchecked & checked.exits & !checked.lost;
        }
        checked.block(body);
        let proved = checked.completed() & unchecked;
        // Uncertain transfer can discard a proof. It must never add one as callee summaries grow.
        if checked.rebind && checked.uncertain {
            self.checked_prefix(reqs);
            self.closed = 0;
            self.div = false;
            self.block(body);
            return self.completed() & proved;
        }
        proved
    }

    fn root(&self, id: ExprId) -> u64 {
        let roots = self.roots(id);
        if roots.is_power_of_two() { roots } else { 0 }
    }

    fn roots(&self, mut id: ExprId) -> u64 {
        loop {
            match self.arena.get_expr(id).0 {
                Expr::Ident(n) if self.c.is_local_expr(id) => return self.named_roots(n),
                Expr::AddrOf(x) => match self.arena.get_expr(*x).0 {
                    Expr::Deref(p) => id = *p,
                    _ => return 0,
                },
                _ => return 0,
            }
        }
    }

    fn declare(&mut self, name: &'a str, roots: u64) {
        // An untracked origin still occupies a local slot. A later write is an assignment.
        self.names.push((name, roots));
    }

    fn named_roots(&self, name: &str) -> u64 {
        self.names.iter().rev().find(|(n, _)| *n == name).map_or(0, |v| v.1)
    }

    fn rebind(&mut self, name: &'a str, roots: u64) {
        let old = self.names.iter().rposition(|(n, _)| *n == name);
        if let Some(i) = old {
            let before = self.names[i].1;
            if before == roots { return; }
            let after = if roots == 0 { !0 } else { roots };
            if before == after { return; }
            self.invalidate_pending(before);
            if self.varying && (before | roots) != 0 { self.lost |= before | after; }
            if self.prefix {
                self.rebind = true;
                self.names[i].1 = after;
            } else {
                // Forget the overwritten alias while keeping independent closes of the owner.
                self.names[i].1 = 0;
            }
        } else {
            self.declare(name, roots);
        }
    }

    fn exit(&mut self, closed: u64) {
        self.exits &= closed | self.defer_mask;
    }

    fn refresh_pending(&mut self) {
        self.defer_mask = pending_mask(&self.deferred[self.defer_base..]);
    }

    fn invalidate_pending(&mut self, roots: u64) {
        self.rebound |= roots;
        if self.defer_mask & roots == 0 { return; }
        // A defer reads its binding at exit. A use holds the value it bound.
        for (bits, late) in &mut self.deferred[self.defer_base..] {
            if *late { *bits &= !roots; }
        }
        self.refresh_pending();
    }

    fn schedule(&mut self, closed: u64, late: bool) {
        if closed != 0 {
            self.deferred.push((closed, late));
            self.defer_mask |= closed;
        }
    }

    fn defer(&mut self, body: &'a [StmtId]) {
        let names = self.prefix.then(|| self.names.clone());
        let closed = std::mem::replace(&mut self.closed, 0);
        let exits = std::mem::replace(&mut self.exits, !0);
        let base = self.defer_base;
        self.defer_base = self.deferred.len();
        self.defer_mask = 0;
        let already_rebound = std::mem::replace(&mut self.rebound, 0);
        let div = std::mem::replace(&mut self.div, false);
        self.block(body);
        let scheduled = if self.div { 0 } else { self.closed & self.exits };
        self.div = div;
        let rebound = std::mem::replace(&mut self.rebound, already_rebound);
        if rebound != 0 { self.deferred_rebind.set(true); }
        if let Some(names) = names { self.names = names; }
        self.closed = closed;
        self.exits = exits;
        self.defer_base = base;
        self.refresh_pending();
        self.invalidate_pending(rebound);
        self.schedule(scheduled, true);
    }

    fn block(&mut self, body: &'a [StmtId]) {
        let mark = self.names.len();
        let defer_mark = self.deferred.len();
        for &sid in body {
            if self.div { break; }
            let stmt = self.arena.get_stmt(sid).0;
            self.uncertain |= self.prefix && matches!(stmt, Stmt::While { .. } | Stmt::ForRange { .. }
                | Stmt::ForIter { .. } | Stmt::Defer(_) | Stmt::UseBind { .. }
                | Stmt::Guard { .. } | Stmt::Assign { op: AssignOp::QQ, .. } | Stmt::Unpack { .. });
            match stmt {
                Stmt::Return(v) => {
                    if let Some(e) = v {
                        self.expr(*e);
                    }
                    if !self.div { self.exit(self.closed); }
                    self.div = true;
                }
                Stmt::Fail(_) => {
                    if let Some(&e) = self.arena.fail_payloads.get(&sid) {
                        self.expr(e);
                    }
                    if !self.div { self.exit(self.closed); }
                    self.div = true;
                }
                Stmt::Break | Stmt::Continue => self.div = true,
                Stmt::Guard { cond, action } => self.guard(sid, *cond, action),
                Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                    self.choices(cond_bind.as_deref(), *cond, then_body, elifs, else_body)
                }
                Stmt::Match { scrut, arms } => self.arms(*scrut, arms),
                Stmt::Expr(e) => self.expr(*e),
                Stmt::With(e) => {
                    self.expr(*e);
                    if !self.div && let Some((key, _)) = self.c.stmt_with_key.get(&sid) {
                        self.declare(key, self.roots(*e));
                    }
                }
                Stmt::UseBind { name, value } => {
                    self.expr(*value);
                    if !self.div {
                        if self.c.stmt_close.contains_key(&sid) { self.schedule(self.root(*value), false); }
                        self.declare(name, 0);
                    }
                }
                Stmt::DeclVar { name, value, .. } => {
                    if let Some(e) = value { self.expr(*e); }
                    if !self.div { self.declare(name, value.map_or(0, |e| self.roots(e))); }
                }
                Stmt::Unpack { names, value, shadow } => {
                    self.expr(*value);
                    if self.div { break; }
                    for n in names.iter().filter(|n| n.as_str() != "_") {
                        if *shadow || !self.names.iter().any(|(name, _)| *name == n) {
                            self.declare(n, 0);
                        } else {
                            self.rebind(n, 0);
                        }
                    }
                }
                Stmt::Assign { target, op: AssignOp::Set, value }
                    if matches!(self.arena.get_expr(*target).0, Expr::Ident(n) if n == "_") =>
                {
                    self.expr_value(*value, false);
                }
                Stmt::Assign { target, op, value } => self.assign(*target, *op, *value),
                Stmt::IncDec { target, .. } => { self.lost |= self.roots(*target); self.expr(*target); }
                Stmt::Trust { body, .. } => self.block(body),
                Stmt::Defer(body) => self.defer(body),
                Stmt::While { bind, cond, body, .. } => {
                    let varying = std::mem::replace(&mut self.varying, true);
                    self.expr(*cond);
                    self.loop_path(bind.as_deref(), None, body);
                    self.div |= self.c.forever_loops.contains(&sid);
                    self.varying = varying;
                }
                Stmt::ForRange { var, start, end, filter, body, .. } => {
                    self.expr(*start);
                    self.expr(*end);
                    self.loop_path(Some(var.as_str()), *filter, body);
                }
                Stmt::ForIter { idx_var, var, iter, filter, body, .. } => {
                    self.expr(*iter);
                    self.loop_path(std::iter::once(var.as_str()).chain(idx_var.as_deref()), *filter, body);
                }
            }
        }
        self.names.truncate(mark);
        for (done, _) in self.deferred.drain(defer_mark..) {
            if !self.div { self.closed |= done; }
        }
        self.refresh_pending();
    }

    fn call(&mut self, id: ExprId, callee: ExprId, args: &[CallArg]) {
        self.expr(callee);
        if self.div { return; }
        let (f, recv) = match self.c.expr_res.get(&id) {
            Some(ExprRes::MethodCall { recv, func }) => (Some(*func), Some(*recv)),
            Some(ExprRes::Fn(f)) => (Some(*f), None),
            None | Some(ExprRes::Local(_)) => (self.c.known_fn(callee, args.len()), None),
            _ => (None, None),
        };
        let builtin = match self.c.expr_res.get(&id) {
            Some(ExprRes::Builtin(builtin)) => Some(builtin),
            _ => None,
        };
        let (mask, write_first, uncertain) = match (f, builtin) {
            (Some(f), _) => {
                let i = f.0 as usize;
                let mask = self.sum.fn_must_close_arg[i];
                (mask, false, self.sum.fn_mutates_param[i] & !mask != 0)
            }
            (_, Some(Builtin::DropVal(Some(_)) | Builtin::Rt(RuntimeFn::Free))) => (2, false, false),
            (_, Some(Builtin::Store | Builtin::VolatileStore | Builtin::MemCopy | Builtin::MemZero)) => {
                (0, true, false)
            }
            _ => (0, false, true),
        };
        // A later argument can rebind an earlier argument's local.
        let mut closed = if mask & 1 != 0 {
            match recv {
                Some(r) => match self.arena.get_expr(r).0 {
                    Expr::Deref(p) if !self.c.is_ty(r, |t| matches!(t, Ty::Ptr { .. })) => self.root(*p),
                    _ => self.root(r),
                },
                None => 1,
            }
        } else { 0 };
        let order = self.c.call_arg_order.get(&id);
        let mut lost = 0;
        for (i, a) in args.iter().enumerate() {
            self.expr(a.value);
            if self.div { return; }
            let k = order.and_then(|o| o.get(i).copied()).unwrap_or(i);
            if k < 63 && mask & (1 << (k + 1)) != 0 { closed |= self.root(a.value); }
            if write_first && i == 0 { lost = self.roots(peel_casts(self.arena, a.value)); }
        }
        self.div = self.c.is_div_call(self.arena, id);
        if !self.div {
            self.closed |= closed;
            self.lost |= lost;
            self.uncertain |= self.prefix && (uncertain || (write_first && lost == 0));
        }
    }

    // Bounds may run before the base. An error in one operand cannot rely on
    // cleanup in another, even when both always run on the successful path.
    fn operands(&mut self, ids: impl IntoIterator<Item = ExprId>) {
        let entry = self.closed;
        let varying = std::mem::replace(&mut self.varying, true);
        let mut all = entry;
        let mut div = false;
        for id in ids {
            self.closed = entry;
            self.div = false;
            self.expr(id);
            if !self.div { all |= self.closed; }
            div |= self.div;
        }
        self.closed = all;
        self.div = div;
        self.varying = varying;
    }

    fn expr(&mut self, id: ExprId) { self.expr_value(id, true); }

    fn expr_value(&mut self, id: ExprId, used: bool) {
        if self.div { return; }
        if matches!(self.c.expr_res.get(&id), Some(ExprRes::Const(_) | ExprRes::FloatConst(_)
            | ExprRes::ConstStr(_) | ExprRes::TypeSize(_) | ExprRes::TypeAlign(_))) { return; }
        let before = self.closed;
        let expr = self.arena.get_expr(id).0;
        self.uncertain |= self.prefix && matches!(expr, Expr::Index { .. } | Expr::Slice { .. }
            | Expr::Binary { .. } | Expr::Coalesce { .. } | Expr::ArrayLit(_) | Expr::ChainedCmp { .. }
            | Expr::InList { .. } | Expr::Lambda { .. });
        match expr {
            Expr::Call { callee, args, .. } => self.call(id, *callee, args),
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } => {
                self.choices(cond_bind.as_deref(), *cond, then_body, elifs, else_body)
            }
            Expr::MatchExpr { scrut, arms } => self.arms(*scrut, arms),
            Expr::Trust { body, .. } => self.block(body),
            Expr::Try(inner) => self.try_result(id, *inner),
            Expr::Catch { .. } => self.caught_result(id),
            Expr::Lambda { .. } => if let Some(ExprRes::Closure { captures, .. }) = self.c.expr_res.get(&id) {
                for (n, _, _) in captures { self.lost |= self.named_roots(n); }
            }
            Expr::AddrOf(x) => {
                // Only an observable address can give another expression access to this binding.
                if used { self.lost |= self.roots(*x); }
                self.expr(*x);
            }
            Expr::Unary { inner, .. }
            | Expr::Deref(inner)
            | Expr::Cast { inner, .. }
            | Expr::Field { base: inner, .. } => self.expr(*inner),
            Expr::Index { base, idx, .. } => self.operands([*base, *idx]),
            Expr::Slice { base, start, end } => self.operands(std::iter::once(*base).chain(*start).chain(*end)),
            Expr::FStr(parts) => {
                for p in parts {
                    if let FPart::Expr(e, _) = p {
                        self.expr(*e);
                    }
                }
            }
            Expr::StructLit { fields, .. } => {
                for f in fields {
                    self.expr(f.value);
                }
            }
            Expr::Binary { op: BinOp::LogAnd | BinOp::LogOr, lhs, rhs }
            | Expr::Coalesce { lhs, rhs } => self.lazy_rhs(*lhs, *rhs),
            Expr::Binary { lhs, rhs, .. } => { self.expr(*lhs); self.expr(*rhs); }
            Expr::ArrayLit(es) => {
                for &e in es { self.expr(e); }
                self.closed &= before;
            }
            Expr::ChainedCmp { vals, .. } => self.comparisons(vals.iter().copied()),
            Expr::InList { val, items } => self.comparisons(std::iter::once(*val).chain(items.iter().copied())),
            Expr::GenericRef { base, .. } => self.expr(*base),
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_)
            | Expr::None | Expr::Ident(_) | Expr::DotIdent(_) => {}
        }
    }
}
