//! Bounded forward worklist runner for the Safety CFG solver.
use super::*;
use super::call::close_effects::{self, DIAG_CONDITIONAL_CLOSE, DIAG_CLEANUP_MUT, DIAG_MANAGED_CLOSE};
use super::super::summary::{DIAG_ERASED_CLEANUP, DIAG_ERASED_INVOKE};
use crate::check::erased::retention_message;

mod liveness;
use liveness::Live;

// Resolve a named owner while the typed operations are still available.
// The source location alone cannot distinguish captures of the same closure.
pub(crate) fn owner_message(c: &Checked, facts: &Facts, cfg: &Scfg, d: &Diag, diags: &[Diag]) -> Option<String> {
    let local = |id| match c.expr_res.get(&id)? { ExprRes::Local(n) => Some(n.as_str()), _ => None };
    let copies = cfg.ops.iter().filter(|o| o.kind == SC_COPY && place_key(cfg, o.src) == d.place);
    if matches!(d.kind, DIAG_MANAGED_MOVE | DIAG_BORROW_CLEANUP) {
        let managed = d.kind == DIAG_MANAGED_MOVE;
        let mut ops = copies.filter(|o| if managed { o.flags == SC_TAKE_MANAGED && o.span == d.primary } else { o.src == o.place });
        let name = ops.find_map(|o| local(ExprId(o.origin_expr)))?;
        if !managed { return Some(crate::check::drop_borrow::borrowed_cleanup_msg(name)); }
        return Some(format!("cannot move '{name}' from a 'use' binding (bind without 'use' to transfer ownership)"));
    }
    if d.global_arg { return Some(format!("call {}", crate::check::view_coerce::GLOBAL_BORROW)); }
    if d.kind == DIAG_ESCAPE && d.primary == d.origin && d.primary == d.invalidation && root_kind(d.place) == SC_ROOT_LOCAL
        && cfg.ops.iter().any(|o| o.kind == SC_CALL && o.span == d.primary && o.place != SC_NO && place_key(cfg, o.place) == d.place
            && call::receiver(c, *o).is_some_and(|id| matches!(c.expr_res.get(&id), Some(ExprRes::Local(_)))
                && matches!(c.types.get(c.ty_of(id)), Ty::Struct(_)))) {
        return Some("method may store a reference to the local receiver in a global (use a global receiver or copy the data)".into());
    }
    if d.kind == DIAG_NON_SEND { return send_field_message(c, cfg, d); }
    if d.kind == DIAG_VIEW_MUT && root_kind(d.place) == SC_ROOT_GLOBAL {
        let global = &c.globals.get((d.place & 0x00ff_ffff) as usize)?.name;
        for op in &cfg.ops {
            if op.span == d.primary && op.kind == SC_COPY && op.src == op.place
                && let Some(ExprRes::Local(name)) = c.expr_res.get(&ExprId(op.origin_expr)) {
                return Some(format!("use of '{name}' invalidated by mutation of '{global}'"));
            }
        }
        return Some(format!("use of view invalidated by mutation of '{global}'"));
    }
    if d.kind == DIAG_VIEW_MUT && !d.iteration_read && root_kind(d.owner) == SC_ROOT_LOCAL && d.owner & (1 << 52) == 0 {
        let op = cfg.ops.iter().find(|o| o.kind == SC_CALL && o.subkind == 0 && o.span == d.invalidation
            && place_key(cfg, o.place) == root_only(d.owner) && cfg.places[o.place as usize].projection_len == 0)?;
        let ExprRes::MethodCall { recv, .. } = c.expr_res.get(&ExprId(op.origin_expr))? else { return None };
        let owner = local(*recv).filter(|s| !s.contains('$') && matches!(c.types.get(c.ty_of(*recv)), Ty::Struct(_)))?;
        let view = copies.filter(|o| o.subkind == 0 && o.span == d.primary && o.src == o.place && cfg.places[o.src as usize].projection_len == 0)
            .find_map(|o| local(ExprId(o.origin_expr)).filter(|name| !name.contains('$')));
        let subject = view.map_or_else(|| "view".into(), |v| format!("'{v}'"));
        return Some(format!("use of {subject} invalidated by mutation of '{owner}'"));
    }
    if d.kind == DIAG_ALIAS_MUT && root_kind(d.place) == SC_ROOT_GLOBAL && d.place == root_only(d.place)
        && cfg.ops.iter().any(|op| op.kind == SC_CALL && op.span == d.primary
            && c.program.arena.exprs.get(op.origin_expr as usize).is_some_and(|(expr, _)| {
                matches!(expr, Expr::Call { callee, .. } if matches!(c.types.get(c.ty_of(*callee)), Ty::Closure { .. }))
            })) {
        let global = &c.globals.get((d.place & 0x00ff_ffff) as usize)?.name;
        return Some(format!("cannot borrow '{global}' as mutable while also borrowed in the same call"));
    }
    // Partial transfers carry both the binding and the field close.
    if matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE) && d.origin.line != 0 {
        if d.place != root_only(d.place) {
            return Some("cannot replace a field with a closed subfield".into());
        }
        let name = close_effects::name(c, cfg, d.place)?;
        let action = if d.kind == DIAG_DBL_CLOSE {
            if cfg.ops.iter().any(|o| o.kind == SC_DROP && o.subkind == 0 && o.flags != 0
                && place_key(cfg, o.place) == d.place) {
                return Some(format!("double-close of a field during cleanup of '{name}'"));
            }
            "implicitly close"
        } else if cfg.ops.iter().any(|o| o.kind == SC_MOVE && o.span == d.primary
            && matches!(c.expr_res.get(&ExprId(o.origin_expr)), Some(ExprRes::Closure { .. }))) {
            "capture"
        } else { "move" };
        return Some(format!("cannot {action} '{name}' with a closed field"));
    }
    if d.kind == DIAG_FORMAT_RESULT {
        let op = cfg.ops.iter().find(|op| matches!(op.kind, SC_CALL | SC_BORROW) && op.span == d.primary
            && place_key(cfg, op.dst) == d.place && matches!(c.program.arena.exprs.get(op.origin_expr as usize), Some((Expr::FStr(_), _))))?;
        return Some(crate::check::fstr::format_mismatch(&c.types, c.ty_of(ExprId(op.origin_expr))).into());
    }
    if d.kind == DIAG_DEFER_WRITE {
        let store = cfg.ops.iter().find(|op| op.span == d.primary && matches!(op.kind, SC_ASSIGN | SC_MOVE)
            && op.target2 != 0 && place_key(cfg, op.dst) == d.place)?;
        let slot = cfg.places[store.dst as usize];
        let mut name = cfg.ops.iter().find_map(|op| {
            if op.kind != SC_COPY || op.src != op.place || place_key(cfg, op.place) != root_only(d.place) {
                return None;
            }
            let Expr::Ident(name) = &c.program.arena.exprs.get(op.origin_expr as usize)?.0 else { return None };
            Some(name.clone())
        })?;
        let first = slot.projection_start as usize;
        for p in &cfg.projections[first..first + slot.projection_len as usize] {
            match &c.program.arena.exprs.get(p.origin_expr as usize)?.0 {
                Expr::Field { name: field, .. } => { name.push('.'); name.push_str(field); }
                Expr::Index { idx, .. } => match &c.program.arena.get_expr(*idx).0 {
                    Expr::Int(index) => name.push_str(&format!("[{index}]")),
                    _ => break,
                },
                _ => return None,
            }
        }
        return Some(format!("cannot reassign '{name}' while managed by 'defer'"));
    }
    if d.kind == drop_mut::DIAG_REPLACE { return drop_mut::replacement::message(c, facts, cfg, d, diags); }
    if matches!(d.kind, DIAG_CONDITIONAL_CLOSE | DIAG_CLEANUP_MUT | DIAG_MANAGED_CLOSE)
        || (d.kind == DIAG_DBL_CLOSE && cfg.ops.iter().any(|o| o.kind == SC_CALL && o.span == d.primary)) {
        return close_effects::message(c, cfg, d);
    }
    if matches!(d.kind, DIAG_CAPTURE_CLOSE | DIAG_CAPTURE_ELEMENT | DIAG_CAPTURE_MOVE) { return captured_close::message(c, cfg, d); }
    if !matches!(d.kind, DIAG_CLOSED | DIAG_MOVED | DIAG_DBL_CLOSE | DIAG_CLOSE_MOVED)
        || !matches!(root_kind(d.place), SC_ROOT_LOCAL | SC_ROOT_PARAM) { return None; }
    // A projected close can name a local only when it proves the whole owner.
    if d.kind == DIAG_CLOSED {
        let mut indexed = false;
        for (i, &op) in cfg.ops.iter().enumerate() {
            if op.kind != SC_CLOSE || op.span != d.invalidation
                || (place_key(cfg, op.place) == d.place && cfg.places[op.place as usize].projection_len == 0) {
                continue;
            }
            if projection::fixed_close_owner(c, cfg, i as u32 + 1, op) != Some(d.place) { return None; }
            indexed = true;
        }
        if indexed {
            let name = close_effects::name(c, cfg, d.place)?;
            return Some(format!("use of closed/freed variable '{name}'"));
        }
    }
    let close = matches!(d.kind, DIAG_DBL_CLOSE | DIAG_CLOSE_MOVED);
    if close && !cfg.ops.iter().any(|o| o.kind == SC_CLOSE && o.span == d.primary
        && place_key(cfg, o.place) == d.place && cfg.places[o.place as usize].projection_len == 0) { return None; }
    for op in &cfg.ops {
        if !close && op.span != d.primary { continue; }
        if op.kind == SC_COPY && op.src == op.place && place_key(cfg, op.src) == d.place
            && let Some(ExprRes::Local(name)) = c.expr_res.get(&ExprId(op.origin_expr)) {
            let text = match d.kind {
                DIAG_CLOSED => "use of closed/freed variable",
                DIAG_DBL_CLOSE => "double-close of already-closed",
                _ => diag_msg(d.kind),
            };
            return Some(format!("{text} '{name}'"));
        }
        if !close && op.kind == SC_BORROW && op.subkind == 3 && place_key(cfg, op.place) == d.place
            && let Some(ExprRes::Closure { captures, .. }) = c.expr_res.get(&ExprId(op.origin_expr)) {
            let name = &captures.get(op.aux as usize)?.0;
            let text = if d.kind == DIAG_MOVED { "moved owning value" } else { "closed/freed variable" };
            return Some(format!("closure captures {text} '{name}'"));
        }
    }
    None
}

pub(super) fn send_field_message(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<String> {
    use crate::check::{owned::diagnostic_type, safety::thread::append_send_field, safety_util::{is_send_ty, std_short_name}};

    let span = d.primary;
    let mut checks = cfg.ops.iter().filter(|o| o.kind == SC_CHECK_SEND && o.span == span
        && if d.place == 0 { o.subkind == 1 } else { o.subkind == 2 && place_key(cfg, o.src) == d.place });
    let op = checks.next()?;
    if span.end <= span.start || checks.next().is_some() || d.place == 0 && op.aux != op.origin_expr { return None; }
    let (fid, method) = match super::super::summary::resolved_call(c, op.origin_expr)? {
        ExprRes::Fn(fid) => (fid, false),
        ExprRes::MethodCall { func, .. } if d.place == 0 => (func, true),
        _ => return None,
    };
    let f = c.fns.get(fid.0 as usize)?;
    let modules = &c.program.modules;
    // A materialized default can originate in a different module than its caller.
    if modules.iter().find(|m| m.file.0 == span.file)?.is_std { return None; }
    let substs = c.thread_substs.get(fid)?;
    let module = std_short_name(modules, f.module)?;
    let mut name = f.name.split('$').next()?;
    if method && module == "sync" && crate::check::safety_util::is_channel_send(name) {
        let (mi, sender, ts) = c.types.structs.get(f.recv?.0 as usize)?.generic_origin.as_ref()?;
        if *mi != f.module || substs.len() != 1 || ts.iter().ne(substs.values()) { return None; }
        if super::super::args::actual_args(c, op.aux).map(|a| c.ty_of(a.expr)).ne(ts.iter().copied()) { return None; }
        name = sender;
    } else if method && !super::super::summary::shared_lock_scoped_call(c, op.aux) {
        let recv = c.types.structs.get(f.recv?.0 as usize)?;
        if module != "par" || recv.module != f.module || recv.name != "Scope" { return None; }
        name = match name { "go" => "Scope.go", "spawn" => "Scope.spawn", _ => return None };
    }
    if substs.values().any(|ty| *ty == c.types.error || ty.0 == SC_NO) { return None; }
    let mut failed = substs.values().filter(|&&ty| {
        let mode = if name == "map" && f.has_const_slice_of(&c.types, ty) { 3 } else { 2 };
        substs.len() == 1 || !is_send_ty(&c.types, modules, ty, &mut Vec::new())
            || send::check_ty(c, None, ty, mode, &mut Vec::new()).is_some()
    });
    let &ty = failed.next()?;
    if failed.next().is_some() { return None; } // Multiple transfers can fail.
    let future_elem = || match super::super::send_container_args(&c.types, modules, f.ret)? {
        ("Future", [elem]) => Some(*elem),
        _ => None,
    };
    let ty = if d.place == 0 { ty } else if (module, name, f.ret.0) == ("par", "spawn", op.aux) {
        future_elem()?
    } else { return None };
    let kind = || diagnostic_type(&c.types, ty);
    let mut msg = match (module, name, substs.len()) {
        ("par", "spawn" | "pool_spawn" | "Scope.spawn", 1) if send::check_ty(c, None, f.ret, 0, &mut Vec::new()).is_none() =>
            return crate::check::safety::thread::send_capture(&c.types, modules, ty, "par", name, true),
        ("par", "Scope.go", 1) => format!("'par.Scope.go' requires a Send argument, got '{}'", kind()),
        ("par", "go", 2) | ("par", "spawn", 1) if d.place != 0 || future_elem() == Some(ty) =>
            format!("'Future<{}>' requires a Send result type", kind()),
        ("par", "go_void" | "pool_submit" | "for_each" | "reduce", 1)
        | ("par", "map_owned", 2)
        | ("par", "go" | "map" | "with" | "with_mut", 2) | ("par", "join" | "join2", 4) =>
            format!("'par.{name}' requires a Send type argument, got '{}'", kind()),
        ("sync", sender, 1) if method => format!("'{sender}<{}>' requires a Send element type", kind()),
        ("sync", "chan", 1) | ("par", "shared" | "shared_lock" | "locked" | "oneshot", 1) =>
            format!("'{}' requires a Send element type", diagnostic_type(&c.types, f.ret)),
        _ => return None,
    };
    append_send_field(&c.types, modules, ty, &mut msg).then_some(msg)
}

// Lowering numbers generated values consecutively above the AST expression IDs.
// Only release a value at its defining block exit when no other block uses it.
// Alias checks can query a computed pointer by its root result key. A field
// initializer carries the operand type on a different place.
const SC_MULTI: u32 = SC_NO - 1;

fn local_temps(c: &Checked, cfg: &Scfg, base: usize) -> Vec<u32> {
    let mut blocks = vec![0; cfg.places.len()];
    let temp = |pid: u32| {
        let p = cfg.places.get(pid as usize)?;
        if p.root_kind != SC_ROOT_TEMP { return None; }
        (p.root as usize).checked_sub(base)
    };
    let mut last_slice = 0;
    for (i, op) in cfg.ops.iter().enumerate() {
        let mut mark = |pid: u32, pin: u8| {
            let Some(b) = temp(pid).and_then(|j| blocks.get_mut(j)) else { return };
            *b = if pin == 2 || *b == SC_NO { SC_NO }
                 else if *b != 0 && *b != op.block + 1 { if pin == 1 { SC_NO } else { SC_MULTI } }
                 else { op.block + 1 };
        };
        let pointer = op.dst != SC_NO && c.expr_ty.get(&ExprId(op.origin_expr)).is_some_and(|&t| matches!(c.types.get(t), Ty::Ptr { .. }))
            && { let key = place_key(cfg, op.dst); key == root_only(key) };
        let named = pointer && op.kind == SC_COPY && op.src == op.place
            && matches!(c.program.arena.get_expr(ExprId(op.origin_expr)).0, Expr::Ident(_))
            && cfg.places.get(op.src as usize).is_some_and(|p| p.projection_len == 0
                && matches!(p.root_kind, SC_ROOT_LOCAL | SC_ROOT_PARAM | SC_ROOT_GLOBAL));
        mark(op.dst, if pointer && !named { 2 } else { 0 });
        mark(op.src, 0);
        mark(op.place, 0);
        // A joined cursor can read an address evaluated inside one expression arm.
        if op.kind == SC_CALL && op.subkind == 3 && op.src < op.dst && (op.dst as usize) < cfg.places.len()
            && op.dst - op.src > 1 && expr_ty(c, op.origin_expr).and_then(|ty| c.vec_buf_elem(ty)).is_some() {
            for pid in op.src + 1..op.dst { mark(pid, 2); }
        }
        if op.kind == SC_BORROW && cfg.blocks.len() > 1
            && let Some((Expr::AddrOf(inner), _)) = c.program.arena.exprs.get(op.origin_expr as usize)
            && let Some((source, _)) = projection::indexed_source(c, cfg, i, *inner) {
            mark(source, 1);
        }
        if op.kind == SC_CALL && op.subkind == 5 { mark(op.aux, 0); }
        if matches!(op.kind, SC_CALL | SC_UNINIT) {
            for &pid in cfg.values.iter().skip(op.aux as usize).take(op.target as usize) { mark(pid, 0); }
        }
        // The callee temporary precedes every argument. Ignore calls that
        // follow the latest slice and retire table reads at their enclosing call.
        if op.kind == SC_CALL && cfg.blocks.len() > 1 {
            if op.target == 0 && op.place != SC_NO && alias::table::slice_call(c, op.origin_expr) {
                last_slice = op.dst;
            } else if op.target != 0 && op.src < last_slice {
                for arg in super::super::args::actual_args(c, op.origin_expr).take(op.target as usize) {
                    alias::table::places(c, cfg, i, arg.expr, |pid| {
                        if let Some(b) = temp(pid).and_then(|j| blocks.get_mut(j)) && *b != SC_NO && *b != SC_MULTI {
                            *b = op.block + 1;
                        }
                    });
                }
            }
        }
    }
    blocks
}

fn release_temps(cfg: &Scfg, st: &mut State, blocks: &[u32], base: usize, block: usize, live: &Live) {
    let temp_state = |k| (root_kind(k) == SC_ROOT_TEMP)
        .then(|| ((k & 0x00ff_ffff) as usize).checked_sub(base).and_then(|i| blocks.get(i)).copied())
        .flatten();
    let local = |k| temp_state(k) == Some(block as u32 + 1);
    let multi_dead = |k| !cfg.blocks[block].in_expression
        && temp_state(k) == Some(SC_MULTI) && live.dead_temp(block, k, base);
    let temp_dead = |k| local(k) || multi_dead(k);
    // Enclosing expressions can inspect named aliases after evaluating their operands.
    let named_dead = |k| !cfg.blocks[block].in_expression && live.dead(block, k);
    let dead = |k| temp_dead(k) || named_dead(k);
    loop {
        let before = st.deps.len();
        let mut keep = Vec::new();
        for d in &st.deps {
            if dead(d.target) { keep.push(root_only(d.target)); }
            if let Some(storage) = d.storage { keep.push(storage.root(cfg, d.target)); }
        }
        st.deps.retain(|d| !dead(d.place) || keep.contains(&root_only(d.place)) || st.addressed.contains(&root_only(d.place)));
        if st.deps.len() == before { break; }
    }
    let keep_temp = |k| {
        !temp_dead(k) || st.addressed.contains(&root_only(k))
            || st.deps.iter().any(|d| root_only(d.target) == root_only(k)
                || d.storage.is_some_and(|s| s.root(cfg, d.target) == root_only(k)))
    };
    st.closed.retain(|e| keep_temp(e.key));
    st.inval.retain(|e| keep_temp(e.key));
    st.moved.retain(|e| keep_temp(e.key));
}

#[cfg(test)]
pub(crate) fn solve_cfg(c: &Checked, cfg: &Scfg, sum: &Summary, facts: &Facts) -> SolveRes {
    solve_with_inputs(c, cfg, sum, facts, &mut Inputs::default())
}

pub(super) fn successors(cfg: &Scfg, b: usize) -> impl Iterator<Item = usize> {
    let term = cfg.ops.get(cfg.blocks[b].terminator_op as usize);
    term.filter(|op| op.kind == SC_EXIT && op.subkind == SC_BRANCH).into_iter()
        .flat_map(|op| std::iter::once(op.target).chain((op.target2 != op.target).then_some(op.target2)))
        .map(|t| t as usize)
        .filter(|&t| t < cfg.blocks.len())
}

// Iterative depth-first traversal avoids recursive calls for deep branches.
pub(super) fn postorder(cfg: &Scfg) -> Vec<usize> { postorder_from(cfg, cfg.entry, SC_NO) }
pub(super) fn postorder_from(cfg: &Scfg, start: u32, stop: u32) -> Vec<usize> {
    let n = cfg.blocks.len();
    if n == 1 { return vec![cfg.entry as usize]; }
    let mut order = Vec::with_capacity(n);
    let mut seen = vec![false; n];
    let mut stack = Vec::with_capacity(n);
    stack.push(start as usize);
    while let Some(b) = stack.pop() {
        if b >= n {
            order.push(b - n);
        } else if !seen[b] {
            seen[b] = true;
            stack.push(b + n);
            if b as u32 != stop { successors(cfg, b).for_each(|t| stack.push(t)); }
        }
    }
    order
}

pub(super) fn solve_with_inputs(
    c: &Checked, cfg: &Scfg, sum: &Summary, facts: &Facts, inputs: &mut Inputs,
) -> SolveRes {
    let mut res = SolveRes::default();
    if !sum.converged { res.widened = true; return res; }
    if cfg.failed || cfg.blocks.is_empty() { res.converged = true; return res; }
    let mut by_block = vec![Vec::<usize>::new(); cfg.blocks.len()];
    for (i, op) in cfg.ops.iter().enumerate() { if let Some(v) = by_block.get_mut(op.block as usize) { v.push(i); } }
    let base = c.program.arena.exprs.len();
    let temps = local_temps(c, cfg, base);
    let mut states = vec![State::default(); cfg.blocks.len()]; states[cfg.entry as usize].reached = true;
    inputs.seed(cfg, &mut states[cfg.entry as usize]);
    let mut returned = capture::Returned::default();
    let order = postorder(cfg);
    let live = Live::new(c, cfg, facts, &by_block, &order, base);
    let mut in_queue = vec![false; cfg.blocks.len()];
    in_queue[cfg.entry as usize] = true;
    let mut pending = 1;
    // Visit pending blocks in reverse postorder. Forward paths meet before the next loop pass.
    let mut head = order.len();
    let max = (cfg.blocks.len() * 32).clamp(256, 8_192);
    while pending != 0 && !res.saturated && res.iterations < max as u32 {
        if head == 0 { head = order.len(); }
        head -= 1;
        let b = order[head];
        if !in_queue[b] { continue; }
        in_queue[b] = false;
        pending -= 1;
        res.iterations += 1;
        let mut st = states[b].clone();
        for &i in &by_block[b] { transfer(c, cfg, &mut st, sum, &mut returned, cfg.ops[i], i as u32, facts, false, &mut res.diags); }
        if st.saturated { res.saturated = true; break; }
        let term = cfg.blocks[b].terminator_op;
        if term != SC_NO && let Some(op) = cfg.ops.get(term as usize) && op.kind == SC_EXIT && op.subkind == SC_BRANCH {
            release_temps(cfg, &mut st, &temps, base, b, &live);
            for t in [op.target, op.target2] {
                if t == SC_NO { continue; }
                let Some(dst) = states.get_mut(t as usize) else { continue };
                let changed = dst.join(&st);
                res.saturated |= dst.saturated;
                if changed && !in_queue[t as usize] {
                    pending += 1; in_queue[t as usize] = true;
                }
            }
        }
    }
    res.widened = pending != 0 || res.saturated || states.iter().any(|s| s.saturated);
    res.converged = !res.widened;
    if res.widened { return res; }
    projection::address::optional_reads(c, cfg, facts, sum, &mut res.diags);
    for (b, mut st) in states.into_iter().enumerate().filter(|(_, s)| s.reached) {
        for &i in &by_block[b] {
            let op = cfg.ops[i];
            if op.kind == SC_CALL && st.trust == 0 { inputs.calls.collect(c, cfg, &st, op); }
            if op.kind == SC_BORROW && op.subkind == 3 && op.aux == 0 { inputs.collect(c, cfg, &st, &returned, i); }
            if st.trust == 0 && op.kind == SC_BORROW && op.subkind == 2 { drop_mut::replacement::with_owner(c, cfg, facts, op, &mut res.diags); }
            if op.kind == SC_EXIT && op.subkind == SC_RETURN { drop_mut::replacement::parameters(c, cfg, &st, facts, sum, op, &mut res.diags); }
            transfer(c, cfg, &mut st, sum, &mut returned, op, i as u32, facts, true, &mut res.diags);
        }
        res.saturated |= st.saturated;
    }
    call::cell_reads(c, cfg, &mut res.diags);
    if res.diags.len() > 1 { call::loans::group_reports(cfg, &mut res.diags, |o|
        (o.target == 1 && super::super::summary::identity_arg(c, o.origin_expr)).then(|| cfg.values[o.aux as usize])); }
    if res.saturated { res.diags.clear(); res.widened = true; res.converged = false; }
    res
}

pub(crate) fn diag_code(kind: u8) -> &'static str {
    match kind {
        drop_mut::DIAG_REPLACE | DIAG_CONDITIONAL_CLOSE | 1 | 2 | 9 | 10 | 11 | DIAG_TEMP_RECEIVER | DIAG_PLACE_MOVE
        | DIAG_FIELD_MOVE | DIAG_CONST_PAYLOAD | DIAG_ENUM_PAYLOAD | DIAG_ITER_MOVE
        | DIAG_BIND_INTERIOR | DIAG_GLOBAL_MOVE | DIAG_CAPTURE_CLOSE | DIAG_OWNED_CLOSE
        | DIAG_CAPTURE_ELEMENT | DIAG_CAPTURE_MOVE | DIAG_BORROW_CLEANUP | DIAG_MANAGED_CLOSE => "E123",
        DIAG_DEFER_WRITE | captured_close::DIAG_AMBIGUOUS_CLOSE | DIAG_FORMAT_BORROW | DIAG_MANAGED_MOVE => "E123",
        projection::address::DIAG_OPTIONAL_PLACE => "E123",
        DIAG_FORMAT_RESULT => "E116",
        DIAG_CLEANUP_MUT | 3..=7 => "E130",
        8 | DIAG_OWNED_CAPTURE | DIAG_UNLOCKED_BORROW | DIAG_ERASED_INVOKE
        | DIAG_ERASED_CLEANUP => "E122",
        DIAG_ALIAS_MUT | DIAG_RESERVED_CALL => "E132",
        DIAG_NON_SEND | DIAG_CELL_VIEW => "E134",
        projection::address::DIAG_TEMP_OWNER_ADDRESS => "E123",
        DIAG_CONTRACT_PARAM | DIAG_CONTRACT_LOCAL => "E123",
        _ => "E122",
    }
}

const DIAG_DEFER_WRITE: u8 = 48;

pub(super) fn defer_write(cfg: &Scfg, op: ScfgOp, out: &mut Vec<Diag>) {
    let marker = cfg.ops[op.target2 as usize - 1];
    emit(out, diag(DIAG_DEFER_WRITE, cfg, place_key(cfg, op.dst), op.span, marker.span, op.span));
}

pub(crate) fn diag_msg(kind: u8) -> &'static str {
    match kind {
        DIAG_DEFER_WRITE => "cannot reassign a pointer needed by a deferred close",
        captured_close::DIAG_AMBIGUOUS_CLOSE => "ambiguous cleanup target, close each owner in its own branch",
        drop_mut::DIAG_REPLACE => "cannot drop the old value automatically (mutate in place or assign directly to the owner)",
        DIAG_CONTRACT_PARAM => "a contract cannot move or close an owning parameter",
        DIAG_CONTRACT_LOCAL => "a postcondition cannot move or close an owning local",
        DIAG_CONDITIONAL_CLOSE => "helper may leave an owner only conditionally closed",
        DIAG_MANAGED_CLOSE => "cannot manually close a 'use' variable",
        projection::address::DIAG_OPTIONAL_PLACE => crate::check::drop_projection::OPTIONAL_PLACE,
        DIAG_MANAGED_MOVE => "cannot move a value from a 'use' binding (bind without 'use' to transfer ownership)",
        DIAG_CLEANUP_MUT => "cleanup invalidated by owner mutation",
        DIAG_BORROW_CLEANUP => "cleanup may also close borrowed owner",
        1 => "use of closed/freed value",
        2 => "use of moved owning value",
        3 => "use of view after owner was closed",
        4 => "use of view after owner was moved",
        5 => "use of view invalidated by owner mutation",
        6 => "self-borrowing view stored into its own owner",
        7 => "self-borrowing view stored through alias into its owner",
        8 => "returned view escapes local or temporary storage",
        diagnostic_sites::DIAG_TEMP_VIEW => crate::check::view_coerce::TEMP_VIEW,
        DIAG_FORMAT => crate::check::fstr::FORMAT_ESCAPE,
        DIAG_FORMAT_RESULT => crate::check::fstr::FORMAT_MISMATCH,
        DIAG_FORMAT_BORROW => "bind the formatted buffer before borrowing it as an argument",
        DIAG_UNLOCKED_BORROW => "view of locked data escapes the SharedLock callback. Return a scalar or make an owned copy inside the callback",
        DIAG_OWNED_CAPTURE => "owned closure cannot capture borrowed or arena-backed value",
        DIAG_ERASED_INVOKE | DIAG_ERASED_CLEANUP => retention_message(kind == DIAG_ERASED_CLEANUP),
        DIAG_CAPTURE_MOVE => "cannot move captured owning variable out of closure",
        DIAG_CAPTURE_ELEMENT => "cannot manually close element borrowed from a captured owner",
        DIAG_CAPTURE_CLOSE => "cannot close captured variable inside closure",
        DIAG_OWNED_CLOSE => "cannot close a captured owner inside an owned closure",
        9 => "double close of owning value",
        10 => "close of moved owning value",
        11 => "take/drop of uninitialized mem.Uninit slot",
        DIAG_NON_SEND => "non-Send value transferred across thread boundary",
        DIAG_CELL_VIEW => "interior-mutable cell requires a view-free element type",
        DIAG_PLACE_MOVE => "cannot move owning value out of indexed/dereferenced place. Borrow with '&' instead",
        DIAG_GLOBAL_MOVE => "cannot move a global owning value, borrow with '&' instead",
        DIAG_FIELD_MOVE => crate::check::implicit::FIELD_MOVE_MSG,
        DIAG_ITER_MOVE => "cannot move owning element out of iterator in 'for' (use '.iter_ref()' to borrow, '.into_iter()' to consume, or index with '&')",
        DIAG_BIND_INTERIOR => "cannot borrow interior-mutable payload by value through pointer",
        DIAG_CONST_PAYLOAD => crate::check::safety_state::BORROWED_PAYLOAD,
        DIAG_ENUM_PAYLOAD => crate::check::safety_state::ENUM_PAYLOAD,
        DIAG_TEMP_RECEIVER => "bind the temporary receiver before calling a mutating method",
        projection::address::DIAG_TEMP_OWNER_ADDRESS => "cannot take address of a temporary owner (bind it first)",
        DIAG_RESERVED_CALL => "cannot move a value while its address is needed for a closure call",
        DIAG_ALIAS_MUT => "cannot borrow value as mutable while also borrowed in the same call",
        _ => "safety CFG violation",
    }
}
