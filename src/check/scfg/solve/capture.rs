//! Effects of a closure's hidden arguments at invocation.
use super::*;
use super::super::{args::actual_args, summary::{call_invoke_args, CaptureWrite, FnSummary, SlotFacts, StoreEdge, CLOSE, MUTATE, RESET, SCALAR}};

// The closure value carries the identity of its first capture operation through
// copies, rebindings and joins. The identity itself has no storage lifetime.
const CLOSURE: u8 = 6;
const INHERITED: u8 = 8;
const RETURNED: u8 = 9;
const FORWARDED_LOCAL: u8 = 10;
const FORWARDED_INHERITED: u8 = 11;
pub(super) fn marker(d: &Dep) -> bool {
    matches!(root_kind(d.target), CLOSURE | INHERITED | RETURNED | FORWARDED_LOCAL | FORWARDED_INHERITED)
}
fn local_marker(target: u64) -> bool { matches!(root_kind(target), CLOSURE | FORWARDED_LOCAL) }
fn from_return(id: u64) -> bool { matches!(root_kind(id), RETURNED | FORWARDED_LOCAL | FORWARDED_INHERITED) }
pub(super) fn inherited_kind(id: u64) -> u8 { if from_return(id) { FORWARDED_INHERITED } else { INHERITED } }
fn forwarded(id: u64) -> u64 {
    let kind = match root_kind(id) { CLOSURE => FORWARDED_LOCAL, INHERITED => FORWARDED_INHERITED, _ => return id };
    (u64::from(kind) << 56) | (id & 0x00ff_ffff)
}

// A solve shares these identities across block states and diagnostic replay.
#[derive(Default)]
pub(super) struct Returned(Vec<Vec<ScfgBinding>>);

impl Returned {
    fn intern(&mut self, row: Vec<ScfgBinding>) -> Option<u64> {
        let i = if let Some(i) = self.0.iter().position(|r| *r == row) { i }
            else {
                if self.0.len() >= MAX_DEPENDENCIES { return None; }
                self.0.push(row);
                self.0.len() - 1
            };
        Some((u64::from(RETURNED) << 56) | i as u64)
    }
}

pub(super) fn binding(cfg: &Scfg, returned: &Returned, id: u64, index: usize) -> Option<ScfgBinding> {
    if root_kind(id) == RETURNED { return returned.0.get((id & 0x00ff_ffff) as usize)?.get(index).copied(); }
    static_binding(cfg, id, index)
}

fn static_binding(cfg: &Scfg, id: u64, index: usize) -> Option<ScfgBinding> {
    let start = (id & 0x00ff_ffff) as usize;
    if matches!(root_kind(id), INHERITED | FORWARDED_INHERITED) { return cfg.inherited.get(start + index).copied(); }
    let op = cfg.ops.get(start.checked_sub(1)? + index)?;
    if op.kind == SC_ASSIGN && index == 0 {
        return Some(ScfgBinding { origin_expr: op.origin_expr, span: op.span, key: u64::MAX });
    }
    if op.kind != SC_BORROW || op.subkind != 3 || op.aux as usize != index { return None; }
    Some(ScfgBinding { origin_expr: op.origin_expr, span: op.span, key: place_key(cfg, op.place) })
}

// Markers alone do not cover every arm of a join. A captured slot can also
// be rebound by another closure. Only trust direct, unaliased definitions.
pub(super) fn local_bindings(c: &Checked, cfg: &Scfg, st: &State, callee: ExprId, active: u64) -> bool {
    if st.saturated || !matches!(c.program.arena.get_expr(callee).0, Expr::Ident(_)) { return false; }
    let key = alias::expr_key(c, cfg, callee, 0);
    if root_kind(key) != SC_ROOT_LOCAL || key != root_only(key) || st.is_addressed(key) { return false; }
    let mut found = false;
    for o in &cfg.ops {
        if o.kind == SC_BORROW && root_key(cfg, o.place) == key
            || o.kind == SC_SWAP && (root_key(cfg, o.src) == key || root_key(cfg, o.place) == key) { return false; }
        if root_key(cfg, o.dst) != key { continue; }
        let binding = o.kind == SC_COPY && o.place == SC_NO || o.kind == SC_ASSIGN && o.subkind == 1;
        if !binding || o.flags != 0 || place_key(cfg, o.dst) != key
            || !matches!(c.expr_res.get(&ExprId(o.origin_expr)), Some(ExprRes::Closure { .. }))
            || !st.deps.iter().any(|d| d.place == active && root_kind(d.target) == CLOSURE
                && static_binding(cfg, d.target, 0).is_some_and(|b| b.origin_expr == o.origin_expr)) { return false; }
        found = true;
    }
    found
}

// A closure built here still has a frame-bound environment inside trust.
pub(super) fn check_return(cfg: &Scfg, st: &State, op: ScfgOp, out: &mut Vec<Diag>) {
    let key = place_key(cfg, op.src);
    let Some(d) = st.deps.iter().find(|d| d.place == key && local_marker(d.target)
        && static_binding(cfg, d.target, 0).is_some_and(|b| b.key != u64::MAX)) else { return };
    if !out.iter().any(|d| d.kind == DIAG_ESCAPE && d.primary == op.span) {
        out.push(diag(DIAG_ESCAPE, cfg, d.target, op.span, d.origin, op.span));
    }
}

// The closure check may already have reported this same returned environment.
pub(super) fn return_reported(st: &State, source: u64, origin: ScfgSpan, out: &[Diag]) -> bool {
    out.iter().any(|r| r.kind == DIAG_ESCAPE && r.origin == origin && local_marker(r.place)
        && st.source_deps(source).any(|d| d.target == r.place))
}

pub(super) fn bind(st: &mut State, place: u64, origin: ScfgSpan) {
    if st.current_op == 0 { return; }
    let target = ((CLOSURE as u64) << 56) | st.current_op as u64;
    let _ = add_dep(st, Dep { place, target, origin, epoch: true, ..Dep::default() });
}

// Callback bodies can write globals even when their environments are empty.
// A missing identity still represents an open callback.
fn globals(c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, active: u64) -> u64 {
    let mut pending = vec![active];
    let mut mask = 0;
    let mut i = 0;
    while i < pending.len() {
        let key = pending[i];
        i += 1;
        let mut found = false;
        for d in st.deps.iter().filter(|d| d.place == key && marker(d)) {
            // A return summary can establish possible identities without
            // enumerating all branch results.
            if from_return(d.target) { return u64::MAX; }
            let Some(first) = static_binding(cfg, d.target, 0) else { return u64::MAX };
            let Some(ExprRes::Closure { thunk, captures }) = c.expr_res.get(&ExprId(first.origin_expr)) else { return u64::MAX };
            found = true;
            let cs = sum.fns[thunk.0 as usize];
            mask |= cs.glob_mut;
            if mask == u64::MAX { return mask; }
            let base = c.fns[thunk.0 as usize].params.len() + 1;
            for j in 0..captures.len() {
                if !sum.slot_facts(cs, base + j).invoke_p { continue; }
                let Some(cap) = static_binding(cfg, d.target, j).filter(|cap| cap.origin_expr == first.origin_expr) else { return u64::MAX };
                if !pending.contains(&cap.key) { pending.push(cap.key); }
            }
        }
        if !found { return u64::MAX; }
    }
    mask
}

pub(super) fn specialize(c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, op: ScfgOp, cs: &mut FnSummary) {
    if c.globals.is_empty() || (cs.glob_mut == 0 && cs.invoke_p == 0) { return; }
    let Some((Expr::Call { callee, .. }, _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { return };
    if matches!(c.types.get(c.ty_of(*callee)), Ty::Closure { .. }) {
        cs.glob_mut = globals(c, cfg, st, sum, place_key(cfg, op.src));
    }
    if cs.invoke_p == 0 || cs.glob_mut == u64::MAX { return; }
    for (i, a) in actual_args(c, op.origin_expr).enumerate().take(op.target as usize) {
        if !sum.slot_facts(*cs, a.param.unwrap_or(i) + 1).invoke_p
            || !matches!(c.types.get(c.ty_of(a.expr)), Ty::Closure { .. }) { continue; }
        let Some(&p) = cfg.values.get(op.aux as usize + i) else { cs.glob_mut = u64::MAX; return };
        cs.glob_mut |= globals(c, cfg, st, sum, place_key(cfg, p));
    }
}

fn closure_result(c: &Checked, op: ScfgOp) -> bool {
    op.dst != SC_NO && expr_ty(c, op.origin_expr).is_some_and(|ty| matches!(c.types.get(ty), Ty::Closure { .. }))
}

fn project(key: u64, path: u32) -> u64 {
    if path == SC_NO { return key; }
    copy_dep_place((key & 0xff00_0000_00ff_ffff) | ((path as u64) << 24), key, root_only(key)).unwrap_or(key)
}

struct Call<'a> {
    c: &'a Checked,
    cfg: &'a Scfg,
    st: &'a mut State,
    sum: &'a Summary,
    op: ScfgOp,
    emit: bool,
    out: &'a mut Vec<Diag>,
}

impl Call<'_> {
    fn owner(&self, key: u64) -> bool {
        self.cfg.ops.iter().any(|o| place_key(self.cfg, o.dst) == key && o.kind == SC_MOVE)
    }

    fn forward(&mut self, dst: u64, source: u64, arena: bool, closure: bool) {
        let span = self.op.span;
        let mut deps: Vec<_> = self.st.source_deps(source).filter(|d| d.lifetime() || closure && marker(d)).copied().collect();
        if deps.is_empty() && (self.owner(source) || arena || !local_temp(source)) {
            deps.push(Dep { target: source, origin: span, ..Dep::default() });
        }
        for d in deps {
            if self.emit && local_temp(d.target) && (dst == u64::MAX || matches!(root_kind(dst), SC_ROOT_GLOBAL | SC_ROOT_PARAM)) {
                emit(self.out, diag(DIAG_ESCAPE, self.cfg, d.target, span, d.origin, span));
            }
            if dst != u64::MAX {
                let target = if closure && marker(&d) { forwarded(d.target) } else { d.target };
                let _ = add_dep(self.st, Dep { place: dst, target, kind: if arena { 3 } else { d.kind }, address: false, ..d });
            }
        }
    }

    // Walk the projection in reverse, then resolve each load against the caller's
    // current bindings. A store to a pointer slot stops at the slot itself.
    fn targets(&self, key: &mut u64, write: CaptureWrite) -> Option<Vec<u64>> {
        let mut id = ExprId(write.expr);
        if write.expr == SC_NO { return None; }
        let pointer = |e| matches!(self.c.types.get(self.c.ty_of(e)), Ty::Ptr { .. });
        let mut steps = Vec::new();
        if !write.store && pointer(id) { steps.push(None); }
        loop {
            match *self.c.program.arena.get_expr(id).0 {
                Expr::Ident(_) => match self.c.expr_res.get(&id) {
                    Some(ExprRes::Capture(..)) if write.slot != 0 => break,
                    Some(ExprRes::SelfField(_, index)) if write.slot == 0 => {
                        *key = compose_field(*key, *index as u64);
                        break;
                    }
                    _ => return None,
                },
                Expr::Field { base, .. } => {
                    let Some(ExprRes::FieldAccess(_, i)) = self.c.expr_res.get(&id) else { return None };
                    steps.push(Some(*i as u64));
                    if pointer(base) { steps.push(None); }
                    id = base;
                }
                Expr::Deref(base) => { steps.push(None); id = base; }
                Expr::AddrOf(base) if steps.last() == Some(&None) => { steps.pop(); id = base; }
                Expr::Cast { inner, .. } if self.c.ty_of(inner) == self.c.ty_of(id) => id = inner,
                _ => return None,
            }
        }
        let mut keys = vec![*key];
        for (depth, step) in steps.into_iter().rev().enumerate() {
            if let Some(field) = step {
                for k in &mut keys {
                    *k = compose_field(*k, field);
                    if *k & (1 << 52) != 0 { return None; }
                }
            } else {
                let mut next = Vec::new();
                for k in keys {
                    // Only an address redirects an incoming pointer, even after a view store.
                    let incoming = depth == 0 && root_kind(k) == SC_ROOT_PARAM && root_only(k) == k && pointer(id);
                    if incoming {
                        reach::follow(&self.st.deps, &mut next, k, reach::Edges::Pointee);
                        if next.is_empty() || next.len() == 1 && self.st.deps.iter().any(|d|
                            d.place == k && d.address && d.physical() && d.conditional) { next.push(k); }
                    } else {
                        if !self.st.deps.iter().any(|d| d.place == k && d.physical() && d.kind <= 2) { return None; }
                        reach::follow(&self.st.deps, &mut next, k, reach::Edges::Pointer);
                    }
                }
                if next.is_empty() { return None; }
                keys = next;
            }
        }
        Some(keys)
    }

    // Slot zero includes the receiver and its addressed fields. A view
    // replacement can also affect the backing storage of a field.
    fn receiver_conflict(&self, active: u64, targets: &[u64], changes: bool) -> bool {
        let Some(receiver) = self.argument_place(0) else { return false };
        if overlap(receiver, active) { return false; }
        let hit = |key| targets.iter().any(|&target| overlap(key, target));
        let borrowed = |key| hit(key) || self.st.deps.iter().any(|d| d.lifetime()
            && (changes || d.address && d.physical()) && overlap(d.place, key)
            && ((d.place | key) & (1 << 52) != 0 || field_tag(d.place) > field_tag(key))
            && hit(d.target));
        let projected = receiver != root_only(receiver);
        if projected || root_kind(receiver) == SC_ROOT_PARAM {
            let pointer = call::receiver(self.c, self.op)
                .is_some_and(|id| matches!(self.c.types.get(self.c.ty_of(id)), Ty::Ptr { .. }));
            // A definite rebind redirects a pointer parameter away from its incoming object.
            if (projected || pointer) && let Some((keys, first, definite)) =
                assign::selection(self.c, self.cfg, &self.st.deps, self.op.place, projected, pointer)
                && first > 0 && (projected || definite) {
                return projected && borrowed(receiver) || keys[first..].iter().any(|&key| borrowed(key));
            }
        }
        if borrowed(receiver) { return true; }
        self.st.deps.iter().any(|d| d.address && d.physical() && d.place == receiver && borrowed(d.target))
    }

    fn write(&mut self, mut key: u64, active: u64, write: CaptureWrite) {
        let span = self.op.span;
        let selected = self.targets(&mut key, write);
        let through = !write.store || selected.is_none();
        let mut keys = selected.unwrap_or_else(|| vec![key]);
        if through { reach::extend(&self.st.deps, &mut keys, 0, reach::Edges::Pointee); }
        let changes = write.flags & (MUTATE | CLOSE | RESET) != 0;
        if self.emit && self.receiver_conflict(active, &keys, changes) {
            emit(self.out, diag(DIAG_ALIAS_MUT, self.cfg, key, span, span, span));
        }
        for target in keys {
            if write.flags & SCALAR != 0 { call::loans::scalar_write(self.st, target, span, [u64::MAX; 2]); }
            if !changes { continue; }
            if self.emit {
                for i in 0..self.op.target {
                    let Some(&pid) = self.cfg.values.get((self.op.aux + i) as usize) else { break };
                    let arg = place_key(self.cfg, pid);
                    if arg != active && (self.st.source_deps(arg).any(|d| d.lifetime() && overlap(d.target, target)) || !overlap(arg, active)
                        && reach::targets(&self.st.deps, arg, reach::Edges::Operand).into_iter().any(|p| overlap(p, target)
                            || self.st.deps.iter().any(|d| d.lifetime() && !(d.address && d.physical()) && overlap(d.place, p) && overlap(d.target, target)))) {
                        emit(self.out, diag(DIAG_ALIAS_MUT, self.cfg, key, span, span, span));
                    }
                }
            }
            self.st.kill_splits(target);
            if write.flags & CLOSE != 0 {
                let _ = add_event(&mut self.st.closed, target, span);
                self.st.end_lifetime(target, span);
            } else {
                self.st.inval_except(target, key, span, write.flags & RESET != 0);
            }
        }
    }

    fn writes(&mut self, key: u64, active: u64, effect: SlotFacts, fid: usize, slot: u32) {
        let mut pending = effect.write_flags();
        if pending != 0 && let Some(row) = self.sum.capture_writes.get(fid) {
            for &write in row.iter().filter(|w| w.slot == slot) {
                self.write(key, active, write);
                pending &= !write.flags;
            }
        }
        if pending != 0 {
            self.write(key, active, CaptureWrite { slot, expr: SC_NO, flags: pending, store: false });
        }
    }

    fn install_return(&mut self, returned: &mut Returned, fid: usize, keys: &[u64]) {
        let Some(lambdas) = self.sum.return_closures.get(fid).filter(|row| !row.is_empty()) else { return };
        if !closure_result(self.c, self.op) { return; }
        let place = place_key(self.cfg, self.op.dst);
        let span = self.op.span;
        for &origin_expr in lambdas {
            let Some(ExprRes::Closure { captures, .. }) = self.c.expr_res.get(&ExprId(origin_expr)) else { continue };
            // A reference to a callee local has no caller binding. Its return is
            // diagnosed where that closure is built.
            let row: Option<Vec<_>> = captures.iter().map(|(_, outer, _)| {
                let key = *keys.get((*outer)?)?;
                Some(ScfgBinding { origin_expr, span, key })
            }).collect();
            let Some(mut row) = row else { continue };
            for &ScfgBinding { key, .. } in &row {
                for d in self.st.copied_deps(place, key, true).into_iter().filter(|d| !marker(d)) {
                    let _ = add_dep(self.st, Dep { address: false, ..d });
                }
                let _ = add_dep(self.st, Dep { place, target: key, origin: span, kind: 1, ..Dep::default() });
            }
            if row.is_empty() { row.push(ScfgBinding { origin_expr, span, key: u64::MAX }); }
            let Some(target) = returned.intern(row) else { self.st.saturated = true; return };
            let _ = add_dep(self.st, Dep { place, target, origin: span, epoch: true, ..Dep::default() });
        }
    }

    fn apply(&mut self, returned: &mut Returned, active: u64, indirect: bool, callback_args: &[(u32, u64)]) {
        let cfg = self.cfg;
        let mut ids: Vec<_> = self.st.deps.iter().filter(|d| d.place == active && marker(d)).map(|d| d.target).collect();
        // A captured callback can invoke another captured callback. Its visible
        // arguments and result belong to the inner call, but its writes reach us.
        let direct = ids.len();
        let mut head = 0;
        while head < ids.len() {
            let nested = head >= direct;
            let identity = ids[head];
            head += 1;
            let Some(first) = binding(cfg, returned, identity, 0) else { continue };
            let Some(ExprRes::Closure { thunk, captures }) = self.c.expr_res.get(&ExprId(first.origin_expr)) else { continue };
            let fid = thunk.0 as usize;
            let Some(&cs) = self.sum.fns.get(fid) else { continue };
            // A hidden argument can refer to a global also written by this thunk.
            // The write mask identifies whole globals and has no field paths.
            let global_writes = if self.emit && !indirect && !nested && !cs.glob_all && cs.glob_mut != u64::MAX {
                cs.glob_mut
            } else { 0 };
            let base = self.c.fns[fid].params.len() + 1;
            let mut keys = Vec::new();
            for i in 0..captures.len() {
                let Some(cap) = binding(cfg, returned, identity, i) else { break };
                if cap.origin_expr != first.origin_expr { break; }
                keys.push(cap.key);
                let effect = self.sum.slot_facts(cs, base + i);
                if global_writes != 0 {
                    for d in &self.st.deps {
                        if d.place != cap.key || !d.physical() || root_kind(d.target) != SC_ROOT_GLOBAL
                            || d.target != root_only(d.target) { continue; }
                        let index = d.target & 0x00ff_ffff;
                        if index < 63 && global_writes & (1 << index) != 0 {
                            let span = self.op.span;
                            emit(self.out, diag(DIAG_ALIAS_MUT, cfg, root_only(d.target), span, span, span));
                            break;
                        }
                    }
                }
                self.writes(cap.key, active, effect, fid, (base + i) as u32);
                if effect.glob_p { self.forward(u64::MAX, cap.key, false, false); }
                if !indirect && !nested && (effect.ret_b || effect.ret_a) {
                    self.forward(place_key(cfg, self.op.dst), cap.key, !effect.ret_b, effect.ret_b && closure_result(self.c, self.op));
                }
                if effect.invoke_p {
                    for d in &self.st.deps {
                        if d.place == cap.key && marker(d) && !ids.contains(&d.target) { ids.push(d.target); }
                    }
                }
            }
            let stores = &self.sum.stores;
            let start = stores.partition_point(|e| e.fid < thunk.0);
            for &edge in stores[start..].iter().take_while(|e| e.fid == thunk.0) {
                self.store(&keys, base, edge, indirect || nested, if nested { &[] } else { callback_args });
            }
            if !indirect && !nested { self.install_return(returned, fid, &keys); }
            // The mutating closure still holds its own live receiver. A captured
            // view of the same owner remains stale on subsequent invocations.
            let handles: Vec<_> = self.st.deps.iter().filter(|d| d.target == identity).map(|d| d.place).collect();
            for d in &mut self.st.deps {
                if d.reset_op == self.st.current_op && d.origin == first.span && handles.contains(&d.place) {
                    d.generation = 0;
                    d.reset_op = 0;
                }
            }
        }
    }

    fn store(&mut self, keys: &[u64], base: usize, edge: StoreEdge, indirect: bool,
             callback_args: &[(u32, u64)]) {
        let dst = edge.dst_slot as usize;
        let src = edge.src_slot as usize;
        if dst < base && src < base { return; }
        let slot = |i: usize| {
            if i >= base { return keys.get(i - base).copied(); }
            if indirect { return callback_args.iter().find_map(|&(slot, key)| (slot as usize == i).then_some(key)); }
            if i < 2 { return None; }
            self.cfg.values.get(self.op.aux as usize + i - 2).map(|&p| place_key(self.cfg, p))
        };
        let Some(d) = slot(dst) else { return };
        let Some(s) = slot(src) else { return };
        let source = project(s, edge.src_path);
        if self.emit && dst >= base && local_temp(d) && self.external_store(edge, d) {
            self.forward(u64::MAX, source, edge.arena_src, false);
        }
        // Resolve explicit output pointers before projecting the field being stored.
        let mut outputs = Vec::new();
        if dst < base { reach::follow(&self.st.deps, &mut outputs, d, reach::Edges::Pointee); }
        let outputs = if outputs.is_empty() { std::slice::from_ref(&d) } else { &outputs };
        for &key in outputs { self.forward(project(key, edge.dst_path), source, edge.arena_src, false); }
    }

    // A copied output pointer can still write into its caller. Rebinding
    // the captured local itself does not write through its old contents.
    fn external_store(&self, edge: StoreEdge, key: u64) -> bool {
        self.sum.capture_writes[edge.fid as usize].iter().any(|&w| {
            let mut k = key;
            w.slot == edge.dst_slot && w.flags & (MUTATE | SCALAR) != 0
                && self.targets(&mut k, w).is_some_and(|targets| {
                    targets.iter().any(|&t| matches!(root_kind(t), SC_ROOT_GLOBAL | SC_ROOT_PARAM))
                })
        })
    }

    fn argument_place(&self, slot: u32) -> Option<u64> {
        let (pid, _) = call::slot(self.c, self.cfg, self.op, slot);
        (pid != SC_NO).then(|| place_key(self.cfg, pid))
    }
}

// A move closure's generated receiver stores captures as fields of slot zero.
pub(super) fn owned(c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, op: ScfgOp, fid: u32, out: &mut Vec<Diag>) {
    let f = &c.fns[fid as usize];
    if f.recv.and_then(|s| c.types.owned_invoke(s)) != Some(f.id) { return; }
    let effect = sum.slot_facts(sum.fns[fid as usize], 0);
    let mut call = Call { c, cfg, st, sum, op, emit: false, out };
    let key = place_key(cfg, op.place);
    call.writes(key, key, effect, fid as usize, 0);
}

#[allow(clippy::too_many_arguments)]
pub(super) fn invoke(c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, returned: &mut Returned, op: ScfgOp, cs: FnSummary, emit: bool, out: &mut Vec<Diag>) {
    let Some((Expr::Call { callee, .. }, _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { return };
    let direct = matches!(c.types.get(c.ty_of(*callee)), Ty::Closure { .. });
    let args = actual_args(c, op.origin_expr).enumerate().take(op.target as usize).collect::<Vec<_>>();
    let factory = if direct || sum.return_closures.is_empty() || !closure_result(c, op) { None } else {
        super::super::summary::direct_call_id(c, op.origin_expr).map(|f| f as usize)
            .filter(|&fid| sum.return_closures.get(fid).is_some_and(|row| !row.is_empty()))
    };
    if !direct && factory.is_none() && !args.iter().any(|(i, arg)| sum.slot_facts(cs, arg.param.unwrap_or(*i) + 1).invoke_p) { return; }
    let emit = emit && st.trust == 0;
    let mut call = Call { c, cfg, st, sum, op, emit, out };
    if direct { call.apply(returned, place_key(cfg, op.src), false, &[]); }
    else if let Some(fid) = factory { call.install_return(returned, fid, &[]); }
    let relations = call_invoke_args(c, sum, op.origin_expr);
    for (i, arg) in args {
        if sum.slot_facts(cs, arg.param.unwrap_or(i) + 1).invoke_p
            && let Some(&p) = cfg.values.get(op.aux as usize + i) {
            let callback_slot = arg.param.unwrap_or(i) as u32 + 1;
            let matches: Vec<_> = relations.iter().filter(|edge| edge.callback_slot == callback_slot).collect();
            if matches.is_empty() { call.apply(returned, place_key(cfg, p), true, &[]); }
            for edge in matches {
                let Some(source) = call.argument_place(edge.source_slot) else { continue };
                let source = project(source, edge.source_path);
                let callback = project(place_key(cfg, p), edge.callback_path);
                // A caller-supplied closure can keep a view in its environment.
                // A local source cannot be represented by a parameter summary.
                if emit && edge.callback_arg != 0
                    && root_kind(alias::expr_key(c, cfg, arg.expr, 0)) == SC_ROOT_PARAM
                    && let Ty::Closure { params, .. } = c.types.get(c.ty_of(arg.expr))
                    && params.get(edge.callback_arg as usize - 1).is_some_and(|&ty| is_view_ty(c, ty))
                    && !call.st.deps.iter().any(|d| d.place == callback && marker(d)) {
                    call.forward(u64::MAX, source, false, false);
                }
                call.apply(returned, callback, true, &[(edge.callback_arg + 1, source)]);
            }
        }
    }
}
