//! Replay dominating scalar guards in the verifier's relational domain.
//! A failed proof leaves the original call conflict intact.
use super::*;
use crate::ast::{AssignOp, BinOp, UnOp};
use crate::verify::{GuardOrder, Rel};

#[derive(Clone, Copy, Default)]
struct Proof {
    keys: [Bound; 8],
    len: usize,
    facts: GuardOrder,
    forked: bool,
}

impl Proof {
    fn slot(&mut self, key: Bound) -> Option<usize> {
        let n = self.len;
        if let Some(i) = self.keys[..n].iter().position(|&k| k == key) { return Some(i); }
        *self.keys.get_mut(n)? = key;
        // Literal values and local keys have separate identities. Insert the
        // known order between literals once, when a new slot is assigned.
        if !key.variable {
            for (i, other) in self.keys[..n].iter().enumerate() {
                if other.variable { continue; }
                let (lo, hi) = if other.val < key.val { (i, n) } else { (n, i) };
                self.facts.assume(lo, Rel::LtU, hi);
            }
        }
        self.len += 1;
        Some(n)
    }
}

struct Guard<'a> {
    c: &'a Checked,
    cfg: &'a Scfg,
    st: &'a State,
    root: u64,
    query: Option<(u64, u64)>,
    writes: [u64; 8],
    writes_len: usize,
}

impl Guard<'_> {
    fn unchanged(&self, key: u64) -> bool { !self.writes[..self.writes_len].contains(&key) }

    fn cross(&mut self, op: ScfgOp) -> Option<()> {
        if op.kind == SC_UNINIT && op.subkind == 0 && op.flags == 1 && op.dst == SC_NO && op.src == SC_NO {
            // Resetting the state of a temporary leaves source storage unchanged.
            let place = self.cfg.places.get(op.place as usize)?;
            return (place.root_kind == SC_ROOT_TEMP && place.projection_len == 0).then_some(());
        }
        let dst = self.cfg.places.get(op.dst as usize)?;
        if dst.projection_len != 0 { return None; }
        if dst.root_kind == SC_ROOT_TEMP {
            return matches!(op.kind, SC_COPY | SC_ASSIGN | SC_BORROW).then_some(());
        }
        let direct = match op.kind {
            SC_COPY => op.subkind == 0 && op.place == SC_NO,
            SC_ASSIGN => op.subkind == op_code(AssignOp::Set) && op.place == op.dst,
            _ => false,
        };
        if !direct || dst.root_kind != SC_ROOT_LOCAL || op.flags != 0 { return None; }
        if !is_scalar_ty(self.c, self.c.ty_of(ExprId(op.origin_expr))) { return None; }
        let key = root_key(self.cfg, op.dst);
        if self.st.is_addressed(key) { return None; }
        // Earlier guards see the previous value of this local.
        if self.unchanged(key) {
            *self.writes.get_mut(self.writes_len)? = key;
            self.writes_len += 1;
        }
        Some(())
    }

    fn operand(&self, e: ExprId) -> Option<Bound> {
        if self.c.ty_of(e) != self.c.types.u64_ { return None; }
        let key = |id: ExprId| {
            if !matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(_))) { return None; }
            let k = root_key(self.cfg, *self.cfg.expr_places.get(&id.0)?);
            matches!(root_kind(k), SC_ROOT_PARAM | SC_ROOT_LOCAL).then_some(k)
        };
        let var = |val| Bound { val, variable: true };
        match *self.c.program.arena.get_expr(e).0 {
            Expr::Int(val) => Some(Bound { val, variable: false }),
            Expr::Ident(_) => match self.c.expr_res.get(&e) {
                Some(&ExprRes::Const(val)) => Some(Bound { val, variable: false }),
                _ => key(e).filter(|&k| !self.st.is_addressed(k) && self.unchanged(k)).map(var),
            },
            Expr::Field { base, .. } if matches!(self.c.expr_res.get(&e), Some(ExprRes::SliceLen)) =>
                key(base).filter(|&k| k == self.root && self.unchanged(k)).map(var),
            _ => None,
        }
    }

    fn range(&self, edge: ScfgOp, at: usize) -> Option<(Bound, Option<Bound>)> {
        let index = (u64::from(SC_ROOT_LOCAL) << 56) | u64::from(edge.aux);
        if edge.aux > 0x00ff_ffff || self.st.is_addressed(index) || !self.unchanged(index) { return None; }
        // Reading the end must be pure so the start still names the captured value.
        // Taking an element address can hide the length without invalidating the start.
        let hi = self.operand(ExprId(edge.origin_expr))?;
        Some((Bound { val: index, variable: true }, self.stable(hi, edge, at)))
    }

    fn stable(&self, bound: Bound, edge: ScfgOp, at: usize) -> Option<Bound> {
        if bound.variable && (self.st.is_addressed(bound.val) || !self.stable_limit(bound.val, edge.target2, at)) {
            return None;
        }
        Some(bound)
    }

    fn range_start(&self, edge: ScfgOp, at: usize) -> Option<Bound> {
        let call = self.cfg.ops.get(at.checked_sub(1)?)?;
        if call.kind != SC_CALL || call.subkind != 5 || call.block != edge.block || call.dst != edge.src {
            return None;
        }
        self.stable(self.operand(ExprId(call.origin_expr))?, edge, at)
    }

    fn stable_limit(&self, key: u64, done: u32, at: usize) -> bool {
        // Both endpoints are captured once. Scan all operations lowered before the
        // exit block, including writes after the current borrow and in defers.
        let whole = |p| self.cfg.places.get(p as usize).is_some_and(|s| s.projection_len == 0)
            && root_key(self.cfg, p) == key;
        for (i, op) in self.cfg.ops[at + 1..].iter().enumerate() {
            if op.block == done { break; }
            if i == 256 || op.kind == SC_TRUST || root_key(self.cfg, op.dst) == key { return false; }
            if op.kind == SC_SWAP && (root_key(self.cfg, op.src) == key || root_key(self.cfg, op.place) == key) {
                return false;
            }
            if matches!(op.kind, SC_CALL | SC_CLOSE | SC_UNINIT) && whole(op.place) { return false; }
            if op.kind == SC_BORROW && whole(op.place) && (op.subkind == 3
                || self.c.program.arena.exprs.get(op.origin_expr as usize)
                    .is_some_and(|row| matches!(row.0, Expr::AddrOf(_))))
            {
                return false;
            }
        }
        true
    }

    // A pure element read can preserve an earlier guard. Only plain integer
    // reads at stable local indices can also distinguish the queried points.
    fn element(&self, id: ExprId) -> Option<u64> {
        let Expr::Index { base, idx, checked } = *self.c.program.arena.get_expr(id).0 else { return None };
        let (k, _) = scalar_base(self.c, self.cfg, base, true)?;
        if k != self.root || !self.unchanged(k) { return None; }
        let x = self.operand(idx)?;
        if checked || !x.variable || !matches!(self.c.program.arena.get_expr(idx).0, Expr::Ident(_))
            || !matches!(self.c.types.get(self.c.ty_of(id)), Ty::Int { .. }) { return Some(u64::MAX); }
        Some(x.val)
    }

    fn pair(&self, a: u64, b: u64) -> bool {
        if a == u64::MAX || b == u64::MAX || a == b || self.st.saturated || self.st.trust != 0 { return false; }
        if self.query != Some((a, b)) && self.query != Some((b, a)) { return false; }
        // The call's own address temporaries are expected. Exclude stored aliases.
        !self.st.deps.iter().any(|d| root_only(d.place) == self.root
            || (root_only(d.target) == self.root && root_kind(d.place) != SC_ROOT_TEMP))
    }

    // Every leaf must be pure, including the right operand of a short circuit.
    fn assume(&self, proof: &mut Proof, id: ExprId, truth: bool, depth: u8, right: bool) -> Option<()> {
        if depth == 0 { return None; }
        let expr = self.c.program.arena.get_expr(id).0;
        // A local flag contributes no ordering fact and cannot change an index.
        if matches!(expr, Expr::Ident(_)) && self.c.ty_of(id) == self.c.types.bool_ {
            return matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(_))).then_some(());
        }
        if let Expr::Unary { op: UnOp::Not, inner } = *expr {
            return self.assume(proof, inner, !truth, depth - 1, right);
        }
        if let Expr::ChainedCmp { vals, ops } = expr {
            if ops.len() > 6 || vals.len() != ops.len() + 1 { return None; }
            if !truth {
                if ops.len() != 2 || proof.forked { return None; }
                proof.forked = true;
            }
            for (i, &op) in ops.iter().enumerate() {
                if !truth && i != usize::from(right) { continue; }
                self.compare(proof, op, vals[i], vals[i + 1], truth)?;
            }
            return Some(());
        }
        let Expr::Binary { op, lhs, rhs } = *expr else { return None };
        if (op == BinOp::LogAnd && truth) || (op == BinOp::LogOr && !truth) {
            self.assume(proof, lhs, truth, depth - 1, right)?;
            return self.assume(proof, rhs, truth, depth - 1, right);
        }
        // Limit a walk to two independent alternatives. Each side must
        // pass the same purity checks before either order is trusted.
        if matches!(op, BinOp::LogAnd | BinOp::LogOr) {
            if proof.forked { return None; }
            proof.forked = true;
            return self.assume(proof, if right { rhs } else { lhs }, truth, depth - 1, right);
        }
        if op.is_cmp() && let Some(a) = self.element(lhs) {
            let b = self.element(rhs)?;
            use BinOp::*;
            if matches!((op, truth), (Ne | Lt | Gt, true) | (Eq | Le | Ge, false)) && self.pair(a, b) {
                let x = proof.slot(Bound { val: a, variable: true })?;
                let y = proof.slot(Bound { val: b, variable: true })?;
                proof.facts.assume(x, Rel::Ne, y);
            }
            return Some(());
        }
        self.compare(proof, op, lhs, rhs, truth)
    }

    // Only a guard already accepted by assume can cross its own short-circuit
    // joins. The left edge names the exact expression and a private RHS block.
    fn start(&self, mut id: ExprId, mut block: u32, mut stop: usize, end: usize) -> Option<(u32, usize)> {
        loop {
            let lhs = match *self.c.program.arena.get_expr(id).0 {
                Expr::Unary { op: UnOp::Not, inner } => { id = inner; continue; }
                Expr::Binary { op: BinOp::LogAnd | BinOp::LogOr, lhs, .. } => lhs,
                _ => break,
            };
            if self.cfg.blocks.get(block as usize)?.incoming != SC_NO { return None; }
            let range = end.saturating_sub(256)..stop;
            let i = range.rev().find(|&i| {
                let op = self.cfg.ops[i];
                op.kind == SC_EXIT && op.subkind == SC_BRANCH && op.flags == 0 && op.origin_expr == id.0
                    && op.target2 == block && op.target != block
            })?;
            let edge = self.cfg.ops[i];
            if self.cfg.blocks.get(edge.target as usize)?.incoming as usize != i + 1
                || self.cfg.blocks.get(edge.block as usize)?.terminator_op as usize != i { return None; }
            block = edge.block;
            stop = i;
            id = lhs;
        }
        Some((block, stop))
    }

    fn compare(&self, proof: &mut Proof, op: BinOp, lhs: ExprId, rhs: ExprId, truth: bool) -> Option<()> {
        let a = proof.slot(self.operand(lhs)?)?;
        let b = proof.slot(self.operand(rhs)?)?;
        use BinOp::*;
        let (x, r, y) = match (op, truth) {
            (Eq, true) | (Ne, false) => (a, Rel::Eq, b),
            (Ne, true) | (Eq, false) => (a, Rel::Ne, b),
            (Lt, true) | (Ge, false) => (a, Rel::LtU, b),
            (Le, true) | (Gt, false) => (a, Rel::LeU, b),
            (Gt, true) | (Le, false) => (b, Rel::LtU, a),
            (Ge, true) | (Lt, false) => (b, Rel::LeU, a),
            _ => return None,
        };
        proof.facts.assume(x, r, y);
        Some(())
    }
}

fn available(st: &State, a: Bound, b: Bound) -> bool {
    (a.variable || b.variable) && [a, b].iter().all(|k| k.val != u64::MAX && (!k.variable || !st.is_addressed(k.val)))
}

// A half-open range with equal endpoints contains no element, even
// when the other argument lies on both sides of the boundary.
fn empty(mut proof: Proof, st: &State, s: &Region) -> bool {
    if s.point || !available(st, s.lo, s.hi) { return false; }
    let (Some(x), Some(y)) = (proof.slot(s.lo), proof.slot(s.hi)) else { return false };
    !proof.facts.contradiction() && proof.facts.proves(x, y, false) && proof.facts.proves(y, x, false)
}

// Each direction gets its own query slots. An unavailable endpoint or
// exhausted key table in one direction cannot affect the other one.
fn before(mut proof: Proof, st: &State, lhs: &Region, rhs: &Region) -> bool {
    let (a, b) = (lhs.hi, rhs.lo);
    if (lhs.point && a == b) || !available(st, a, b) { return false; }
    let upper = if a == b { Bound { val: lhs.root, variable: true } } else { b };
    let (Some(x), Some(y)) = (proof.slot(a), proof.slot(upper)) else { return false };
    if proof.facts.contradiction() { return false; }
    // Two points need inequality alone. A point before a slice also
    // needs order, while a slice excludes its upper endpoint.
    (!lhs.point || proof.facts.proves(x, y, true))
        && ((lhs.point && rhs.point) || proof.facts.proves(x, y, false))
}

pub(super) fn prove(c: &Checked, cfg: &Scfg, st: &State, a: &Region, b: &Region) -> bool {
    if st.current_op == 0 { return false; }
    let root = a.root;
    let disjoint = |p| before(p, st, a, b)
        || (!(a.point && b.point) && (before(p, st, b, a) || empty(p, st, a) || empty(p, st, b)));
    let end = st.current_op as usize - 1;
    let Some(call) = cfg.ops.get(end) else { return false };
    let mut block = call.block;
    let mut stop = end;
    let mut proof = Proof::default();
    let mut other = proof;
    let query = (a.point && b.point && a.offset == 0 && b.offset == 0 && a.lo.variable && b.lo.variable)
        .then_some((a.lo.val, b.lo.val));
    let mut guard = Guard { c, cfg, st, root, query, writes: [0; 8], writes_len: 0 };
    // Count only guards so early exits can add unconditional jumps.
    // Each step strictly decreases stop within a window of 256 operations.
    let mut remaining = 8;
    while remaining != 0 {
        if block == cfg.entry { break; }
        let incoming = cfg.blocks[block as usize].incoming as usize;
        if incoming == 0 || incoming > stop || end - incoming >= 256 { break; }
        for op in &cfg.ops[incoming..stop] {
            if op.block != block || op.kind == SC_CHECK_SEND { continue; }
            if guard.cross(*op).is_none() { return false; }
        }
        stop = incoming - 1;
        let edge = cfg.ops[stop];
        if edge.kind != SC_EXIT || edge.subkind != SC_BRANCH || (block != edge.target && block != edge.target2) { break; }
        if cfg.blocks.get(edge.block as usize).is_none_or(|s| s.terminator_op as usize != stop) { break; }
        if edge.target != edge.target2 {
            remaining -= 1;
            if edge.flags == SC_RANGE_GUARD && block == edge.target {
                let Some((i, hi)) = guard.range(edge, stop) else { break };
                let within = |mut p: Proof| {
                    let Some(x) = p.slot(i) else { return false };
                    if let Some(y) = hi.and_then(|v| p.slot(v)) {
                        p.facts.assume(x, Rel::LtU, y);
                        if disjoint(p) { return true; }
                    }
                    let Some(lo) = guard.range_start(edge, stop).and_then(|v| p.slot(v)) else { return false };
                    p.facts.assume(lo, Rel::LeU, x);
                    disjoint(p)
                };
                return within(proof) && (!proof.forked || within(other));
            }
            if edge.flags != SC_GUARD { break; }
            let (id, truth) = (ExprId(edge.aux), block == edge.target);
            if !proof.forked { other = proof; }
            if guard.assume(&mut proof, id, truth, 6, false).is_none() { break; }
            if proof.forked && guard.assume(&mut other, id, truth, 6, true).is_none() { break; }
            if disjoint(proof) && (!proof.forked || disjoint(other)) { return true; }
            let Some(start) = guard.start(ExprId(edge.aux), edge.block, stop, end) else { break };
            (block, stop) = start;
        } else { block = edge.block; }
    }
    false
}
