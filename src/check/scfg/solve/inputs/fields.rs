//! Follow a view and its sibling owner through a call in evaluation order.
use super::*;
use super::super::solve_run::solve_with_inputs;
use crate::check::scfg::{BoolInputs, Walker, args::{actual_args, parameter_ty},
    summary::{direct_call_id, resolved_call}, summary_ast::stable_input};
use crate::span::SourceMap;

#[derive(Clone, Copy, PartialEq, Eq)]
struct Input {
    body: Option<usize>,
    loan: Dep,
    flags: BoolInputs,
}

// Resolve forwarded arguments by their lowered place so inner locals stay distinct.
fn bool_argument(c: &Checked, cfg: &Scfg, outer: BoolInputs, mut id: ExprId) -> Option<bool> {
    let mut invert = false;
    loop {
        match *c.program.arena.get_expr(id).0 {
            Expr::Unary { op: crate::ast::UnOp::Not, inner } => { invert = !invert; id = inner; }
            Expr::Bool(value) => return Some(value ^ invert),
            Expr::Ident(_) => return Some(outer.read(cfg, *cfg.expr_places.get(&id.0)?)? ^ invert),
            _ => return None,
        }
    }
}

fn bool_inputs(c: &Checked, cfg: &Scfg, op: ScfgOp, body: usize, outer: BoolInputs) -> BoolInputs {
    let mut flags = BoolInputs::default();
    let fid = c.fn_bodies[body].0;
    let sig = &c.fns[fid.0 as usize];
    for arg in actual_args(c, op.origin_expr).take(op.target as usize) {
        let Some(pi) = arg.param.filter(|&i| i < u64::BITS as usize) else { continue };
        let Some((_, ty, _)) = sig.params.get(pi) else { continue };
        if *ty != c.types.bool_ { continue; }
        let Some(value) = bool_argument(c, cfg, outer, arg.expr) else { continue };
        flags.known |= 1 << pi;
        if value { flags.values |= 1 << pi; }
    }
    flags
}

struct Job {
    key: Input,
    parents: Vec<usize>,
    hit: bool,
}

#[derive(Default)]
pub(in crate::check::scfg::solve) struct Calls {
    jobs: Vec<Job>,
    sites: Vec<(usize, Dep, ScfgSpan, ScfgSpan)>,
    input: Option<Dep>,
    flags: BoolInputs,
    saturated: bool,
}

impl Calls {
    pub(super) fn seed(&self, st: &mut State) {
        if let Some(loan) = self.input { let _ = add_dep(st, loan); }
    }

    // Repeated calls share the analysis, even when their source columns differ.
    fn enqueue(&mut self, key: Input) -> Option<usize> {
        if self.saturated { return None; }
        if let Some(i) = self.jobs.iter().position(|job| job.key == key) { return Some(i); }
        let index = self.jobs.len();
        if index >= MAX_DEPENDENCIES { self.saturated = true; return None; }
        self.jobs.push(Job { key, parents: Vec::new(), hit: false });
        Some(index)
    }

    // A live view may become stale before its first read. A stale view may be
    // overwritten before use. Collect the incoming state before applying call effects.
    pub(in crate::check::scfg::solve) fn collect(&mut self, c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp) {
        if self.saturated || st.deps.is_empty() || op.subkind != 0 || op.target == 0 && op.place == SC_NO { return; }
        let incoming = self.input;
        let mut deps = st.deps.iter().copied().filter(|d| {
            d.physical() && !d.address && root_only(d.place) == root_only(d.target) && !overlap(d.place, d.target)
                && incoming.is_none_or(|input| d.origin == input.origin && d.target == input.target)
        });
        let Some(head) = deps.next() else { return };
        let fid = direct_call_id(c, op.origin_expr).map(|id| id as usize);
        let body = if let Some(id) = fid {
            let f = c.fns[id].id;
            let index = if c.fn_bodies.get(id).is_some_and(|x| x.0 == f) { id }
                else if let Some(i) = c.fn_bodies.iter().position(|x| x.0 == f) { i }
                else { return };
            if c.fn_bodies[index].4.is_empty() { return; }
            Some(index)
        } else {
            if matches!(resolved_call(c, op.origin_expr), Some(ExprRes::Builtin(_))) { return; }
            None
        };
        let mut inputs = None;
        let mut bind = |slot: usize, sid, pid, expr: Option<ExprId>, ptr, read_only: bool| {
            // Stop after the argument's loads. The selected record can itself
            // carry a pointer to another record with the same field layout.
            let selected = assign::selection(c, cfg, &st.deps, pid, false, ptr);
            let source = expr.filter(|_| (selected.is_none() || !ptr) && root_kind(root_key(cfg, pid)) == SC_ROOT_TEMP)
                .map(|id| alias::expr_key(c, cfg, id, 0))
                .map(|key| {
                    // A forwarding local can carry the incoming field loan
                    // without an address edge of its own.
                    if ptr && root_kind(key) == SC_ROOT_LOCAL && let Some(input) = self.input
                        && let Some(copy) = copy_dep_place(input.place, place_key(cfg, pid), root_only(input.place))
                        && st.deps.iter().any(|d| d.place == copy && d.target == input.target
                            && d.origin == input.origin) {
                        return root_only(input.place);
                    }
                    key
                })
                .filter(|&key| key != u64::MAX && key & (1 << 52) == 0
                    && (!ptr || matches!(root_kind(key), SC_ROOT_PARAM | SC_ROOT_GLOBAL)));
            // A temporary can copy just the incoming fields without an address
            // for the entire record. Preserve its source prefix.
            let (mut keys, first, _) = selected.unwrap_or_default();
            if let Some(key) = source && !keys[first..].contains(&key) { keys.push(key); }
            let param = ((SC_ROOT_PARAM as u64) << 56) | slot as u64;
            for &key in &keys[first..] {
                for d in std::iter::once(head).chain(deps.clone()) {
                    if root_only(key) != root_only(d.place) { continue; }
                    let Some(place) = copy_dep_place(d.place, param, key) else { continue };
                    let Some(target) = copy_dep_place(d.target, param, key) else { continue };
                    if overlap(place, target) { continue; }
                    // Dependency paths can include a different record reached through a pointer.
                    // Only a view and storage within this argument can be rebound as siblings.
                    let field = |k| call::record_field(c, sid, field_tag(k));
                    let Some(view) = field(place) else { continue };
                    if !c.types.is_slice_like(c.types.unwrap_opts(view)) { continue; }
                    let Some(owner) = field(target) else { continue };
                    // A by-value copy has its own inline array. A moved allocation keeps its identity.
                    let copied = slot != 0 && !ptr && d.generation == 0;
                    if (copied || !matches!(c.types.get(owner), Ty::Array { .. }))
                        && c.vec_buf_elem(owner).is_none_or(|(_, ptr, _)| ptr) { continue; }
                    // The reset index and storage path are local to the caller.
                    let loan = Dep { place, target, reset_op: 0, storage: None, ..d };
                    // An unresolved callback may read a stale field or write through
                    // a mutable argument before reading the same view.
                    if body.is_none() && read_only && d.generation == 0 { continue; }
                    let flags = *inputs.get_or_insert_with(|| {
                        body.map(|i| bool_inputs(c, cfg, op, i, self.flags)).unwrap_or_default()
                    });
                    let Some(index) = self.enqueue(Input { body, loan, flags }) else { return };
                    if self.input.is_none() {
                        let inv = if d.generation == 0 { op.span } else { invalidation_span(cfg, st, d, op.span) };
                        self.sites.push((index, d, op.span, inv));
                    }
                }
            }
        };
        if op.place != SC_NO && let Some(sid) = fid.and_then(|id| c.fns[id].recv) {
            let expr = call::receiver(c, op);
            let ptr = expr.is_some_and(|id| matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. }));
            bind(0, sid, op.place, expr, ptr, false);
        }
        for (i, arg) in actual_args(c, op.origin_expr).take(op.target as usize).enumerate() {
            let Some(&pid) = cfg.values.get(op.aux as usize + i) else { break };
            let Some(pi) = arg.param else { continue };
            let ty = match fid {
                Some(id) => c.fns[id].params.get(pi).map(|p| p.1),
                None => parameter_ty(c, op.origin_expr, arg.param),
            };
            if let Some(ty) = ty && let Some((sid, ptr)) = c.types.struct_id_of(ty) {
                let read_only = matches!(c.types.get(ty), Ty::Ptr { is_const: true, .. });
                bind(pi + 1, sid, pid, Some(arg.expr), ptr, read_only);
            }
        }
    }

    fn mark(&mut self, index: usize, work: &mut Vec<usize>) {
        if !self.jobs[index].hit {
            self.jobs[index].hit = true;
            work.push(index);
        }
    }
}

impl Inputs {
    // Solve each incoming loan in isolation. Propagating the results back to callers
    // after collecting all edges also handles a read reached through a recursive call.
    pub(crate) fn solve(&mut self, c: &Checked, sm: &SourceMap, cfg: &Scfg, sum: &Summary, facts: &Facts) -> SolveRes {
        let mut res = solve_with_inputs(c, cfg, sum, facts, self);
        let calls = &mut self.calls;
        if calls.jobs.is_empty() { return res; }
        let mut work = Vec::new();
        let mut next = 0;
        while next < calls.jobs.len() && res.converged && !calls.saturated {
            let i = next;
            next += 1;
            let Input { body, loan, mut flags } = calls.jobs[i].key;
            let Some(index) = body else { calls.mark(i, &mut work); continue };
            let (fid, _, _, _, body) = &c.fn_bodies[index];
            let sig = &c.fns[fid.0 as usize];
            // Only scan the callee once for repeated calls with the same inputs.
            let mut remaining = flags.known;
            while remaining != 0 {
                let pi = remaining.trailing_zeros() as usize;
                remaining &= remaining - 1;
                if !stable_input(c, index, *fid, &sig.params[pi].0) { flags.known &= !(1 << pi); }
            }
            let mut walker = Walker::for_function(c, sm, facts, sig, Some(sum), cfg.cutover);
            walker.bool_inputs = flags;
            let graph = walker.finish_function(body);
            let mut nested = Inputs::default();
            nested.calls.input = Some(loan);
            nested.calls.flags = flags;
            let inner = solve_with_inputs(c, &graph, sum, facts, &mut nested);
            res.iterations += inner.iterations;
            if graph.failed || !inner.converged || nested.calls.saturated {
                calls.saturated = inner.saturated || nested.calls.saturated;
                res.converged = false;
                break;
            }
            if inner.diags.iter().any(|row| row.origin == loan.origin && row.owner == loan.target
                && matches!(row.kind, DIAG_VIEW_MUT | DIAG_VIEW_MOVED | DIAG_VIEW_CLOSED | DIAG_ALIAS_MUT)) {
                calls.mark(i, &mut work);
                continue;
            }
            for child in nested.calls.jobs {
                let Some(index) = calls.enqueue(child.key) else { break };
                calls.jobs[index].parents.push(i);
            }
        }
        if calls.saturated || !res.converged {
            res.saturated |= calls.saturated;
            res.converged = false;
            res.widened = true;
            res.diags.clear();
        } else {
            while let Some(child) = work.pop() {
                for parent in std::mem::take(&mut calls.jobs[child].parents) { calls.mark(parent, &mut work); }
            }
            for (index, d, span, inv) in calls.sites.drain(..) {
                if calls.jobs[index].hit {
                    diagnostic_sites::emit_exact(&mut res.diags, drop_mut::view(cfg, d, span, inv));
                }
            }
        }
        calls.jobs.clear();
        calls.sites.clear();
        calls.saturated = false;
        res
    }
}
