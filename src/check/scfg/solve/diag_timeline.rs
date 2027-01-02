//! Translate resolved CFG evidence before releasing the function's typed operation table.
use super::*;
use super::call::close_effects::{DIAG_CLEANUP_MUT, DIAG_MANAGED_CLOSE};
use crate::span::{FileId, SourceMap, Span};

#[path = "diag_take_sdk.rs"]
mod take_sdk;

// Zero means unseen, one forwards the input (a parameter at entry), and SC_NO
// means unknown or conflicting definitions. Other values identify an op plus two.
#[derive(Clone, Copy, Default)]
struct Flow { input: u32, write: u32, before: u32 }

fn join(a: u32, b: u32) -> u32 {
    if a == 0 || a == b { b } else { SC_NO }
}

fn creator(cfg: &Scfg, owner: u64, at: ScfgSpan) -> u32 {
    if at.line == 0 || !matches!(root_kind(owner), SC_ROOT_LOCAL | SC_ROOT_PARAM) { return SC_NO; }
    let whole = |p| root_key(cfg, p) == owner && cfg.places[p as usize].projection_len == 0;
    let mut flow = vec![Flow::default(); cfg.blocks.len()];
    // Operations can be interleaved across blocks. Observe the value before
    // executing the anchor, since a replacement can itself end an old loan.
    for (i, op) in cfg.ops.iter().enumerate() {
        let f = &mut flow[op.block as usize];
        if op.span == at { f.before = join(f.before, f.write.max(1)); }
        if op.kind == SC_SWAP && (whole(op.src) || whole(op.place)) {
            f.write = SC_NO;
        } else if whole(op.dst) && !(op.kind == SC_ASSIGN && op.subkind > 1) {
            f.write = if matches!(op.kind, SC_ASSIGN | SC_MOVE | SC_COPY | SC_BORROW | SC_UNINIT) {
                i as u32 + 2
            } else { SC_NO };
        }
    }

    // A reachable input can change only once more, from a single definition
    // to unknown. This also accounts for loop backedges and ignores dead arms.
    flow[cfg.entry as usize].input = if root_kind(owner) == SC_ROOT_PARAM { 1 } else { SC_NO };
    let mut pending = vec![cfg.entry as usize];
    while let Some(b) = pending.pop() {
        let f = flow[b];
        let output = if f.write == 0 { f.input } else { f.write };
        for t in solve_run::successors(cfg, b) {
            let dst = &mut flow[t];
            let next = join(dst.input, output);
            if next != dst.input { dst.input = next; pending.push(t); }
        }
    }
    let mut witness = 0;
    for f in flow {
        if f.input != 0 && f.before != 0 {
            witness = join(witness, if f.before == 1 { f.input } else { f.before });
        }
    }
    witness
}

fn point(sp: ScfgSpan) -> Option<Span> {
    (sp.line != 0).then_some(Span { file: FileId(sp.file), start: sp.start, end: sp.start })
}

fn declaration(c: &Checked, cfg: &Scfg, owner: u64, at: ScfgSpan) -> Option<Span> {
    match creator(cfg, owner, at) {
        0 | SC_NO => None,
        1 => {
            let sig = cfg.function(c)?;
            let index = (owner as u32 & 0x00ff_ffff).checked_sub(1)? as usize;
            sig.parameter_site(&c.program.modules, index)
        }
        id => point(cfg.ops[(id - 2) as usize].span),
    }
}

// Rebinding changes the owner but the registered cleanup stays at the use statement.
fn managed(c: &Checked, cfg: &Scfg, owner: u64) -> Option<Span> {
    let drop = cfg.ops.iter().find(|o| o.kind == SC_DROP && o.subkind == 0 && o.flags != 0 && root_key(cfg, o.place) == owner)?;
    let (crate::ast::Stmt::UseBind { .. }, span) = c.program.arena.stmts.get(drop.aux as usize)? else { return None };
    Some(*span)
}

// A move into a new binding has the statement's source site. Record the transferring
// identifier when lowering preserved it as the source of that exact move.
fn transfer(c: &Checked, cfg: &Scfg, owner: u64, at: ScfgSpan) -> Option<Span> {
    let op = cfg.ops.iter().find(|o| o.kind == SC_MOVE && o.span == at && root_key(cfg, o.src) == owner)?;
    let (Expr::Ident(_), span) = c.program.arena.exprs.get(op.origin_expr as usize)? else { return None };
    Some(*span)
}

// A field read copies the base into a temporary. The projected place
// still names the original record when it is held by value.
fn field_owner(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<u64> {
    let op = cfg.ops.iter().find(|o| o.kind == SC_COPY && o.flags == SC_TAKE_FIELD && o.span == d.primary
        && place_key(cfg, o.src) == d.place)?;
    let (Expr::Field { base, .. }, _) = c.program.arena.exprs.get(op.origin_expr as usize)? else { return None };
    if !matches!(c.expr_res.get(base), Some(ExprRes::Local(_))) || !matches!(c.types.get(c.ty_of(*base)), Ty::Struct(_)) {
        return None;
    }
    Some(root_key(cfg, op.place))
}

// A close through a local reference can invalidate the container. Only
// attribute a borrow to a unique assignment from that container's method.
fn element_borrow(c: &Checked, cfg: &Scfg, owner: u64, at: ScfgSpan) -> Option<Span> {
    let close = cfg.ops.iter().find(|o| o.kind == SC_CLOSE && o.span == at)?;
    let key = root_key(cfg, close.place);
    if key == owner || root_kind(key) != SC_ROOT_LOCAL { return None; }
    let id = creator(cfg, key, at).checked_sub(2)?;
    let store = cfg.ops.get(id as usize)?;
    if store.kind != SC_ASSIGN { return None; }
    let call = cfg.ops.iter().find(|o| o.kind == SC_CALL && o.dst == store.src && o.origin_expr == store.origin_expr)?;
    if place_key(cfg, call.place) != owner { return None; }
    let expr = ExprId(call.origin_expr);
    let ExprRes::MethodCall { recv, func } = c.expr_res.get(&expr)? else { return None };
    let (sid, false, elem) = c.vec_buf_elem(c.ty_of(*recv))? else { return None };
    if c.fns[func.0 as usize].module != c.types.structs[sid.0 as usize].module { return None; }
    let Ty::Ptr { inner, .. } = c.types.get(c.ty_of(expr)) else { return None };
    (*inner == elem).then(|| c.program.arena.get_expr(expr).1)
}

// Recover exact operands without changing the existing call-level primary span.
fn alias(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<(u64, Span, Span)> {
    let op = cfg.ops.iter().find(|o| o.kind == SC_CALL && o.span == d.primary)?;
    let arena = &c.program.arena;
    let (Expr::Call { args, .. }, _) = arena.exprs.get(op.origin_expr as usize)? else { return None };
    let actual = super::super::args::actual_args(c, op.origin_expr);
    let mut operands = actual.clone().enumerate().filter(|(_, a)| !crate::check::safety_alias::literal(arena, a.expr));
    if op.place != SC_NO {
        let ExprRes::MethodCall { recv, func } = c.expr_res.get(&ExprId(op.origin_expr))? else { return None };
        if c.fns.get(func.0 as usize)?.effective_effects().0 & crate::types::Effects::STATE.0 != 0 { return None; }
        let (arg, None) = (arena.get_expr(args.get(operands.next()?.0)?.value).1, operands.next()) else { return None };
        return (place_key(cfg, op.place) == d.place).then(|| (root_only(d.place), arena.get_expr(*recv).1, arg));
    }
    let (i, j) = match (operands.next()?, operands.next()?, operands.next()) {
        ((i, _), (j, _), None) => (i, j),
        _ => crate::check::collect::Checker::direct_pair(arena, args, |id| c.expr_res.get(&id), |id, _| is_scalar_ty(c, c.ty_of(id)))?,
    };
    let mut written = actual.take(args.len());
    let (a, b) = (written.nth(i)?, written.nth(j - i - 1)?);
    // Two const reads can conflict with a separate global write in the callee.
    let ExprRes::Fn(fid) = c.expr_res.get(&ExprId(op.origin_expr))? else { return None };
    let f = c.fns.get(fid.0 as usize).filter(|f| f.params.len() == op.target as usize)?;
    if ![f.params.get(a.param?)?, f.params.get(b.param?)?].iter().any(|p| matches!(c.types.get(p.1), Ty::Ptr { is_const: false, .. })) {
        return None;
    }
    let address = |i: usize, id: ExprId| {
        let (Expr::AddrOf(_), span) = arena.get_expr(id) else { return None };
        let dst = *cfg.values.get(op.aux as usize + i)?;
        let o = cfg.ops.iter().find(|o| o.kind == SC_BORROW && o.origin_expr == id.0 && o.dst == dst)?;
        // Compare full field paths even when the packed key cannot represent their suffix.
        let p = cfg.places.get(o.place as usize)?;
        let start = p.projection_start as usize;
        let fields = cfg.projections.get(start..start + p.projection_len as usize)?;
        fields.iter().all(|f| f.kind == SC_PROJ_FIELD).then_some((o.place, p, fields, span))
    };
    let (pid, p, left, first) = address(i, a.expr)?;
    if !matches!(p.root_kind, SC_ROOT_LOCAL | SC_ROOT_PARAM) { return None; }
    let (_, q, right, second) = address(j, b.expr)?;
    if p.root_kind != q.root_kind || p.root != q.root || left.iter().zip(right).any(|(x, y)| x.value != y.value) { return None; }
    (first.file == second.file && first.start < second.start).then(|| (root_key(cfg, pid), first, second))
}

// Walk backwards to encounter the innermost defer first. All operations at
// this site must agree, including copies lowered on different exit edges.
fn scheduled(cfg: &Scfg, at: ScfgSpan) -> Option<Span> {
    let mut found = None;
    let (mut first, mut last) = (usize::MAX, 0);
    for (i, op) in cfg.ops.iter().enumerate().rev() {
        if op.kind == SC_DROP && op.subkind == 1 {
            let end = op.aux as usize;
            if first >= end { continue; }
            if last >= end || found.is_some_and(|s| s != op.span) { return None; }
            found = Some(op.span);
            first = usize::MAX;
        } else if !matches!(op.kind, SC_DROP | SC_EXIT) && op.span == at {
            if first == usize::MAX { last = i; }
            first = i;
        }
    }
    if first != usize::MAX { return None; }
    point(found?)
}

// An edit requires a fresh local, its sole deferred close and a single
// direct consuming call, with no further reads.
fn certify_take(c: &Checked, sm: &SourceMap, cfg: &Scfg, d: &Diag, row: &mut crate::span::Diag) -> Option<()> {
    use crate::ast::{AssignOp, Stmt};
    let sig = cfg.function(c)?;
    let (_, _, requires, ensures, body) = c.fn_bodies.iter().find(|b| b.0 == sig.id)?;
    let &[init, middle, last] = body.as_slice() else { return None };
    if root_kind(d.owner) != SC_ROOT_LOCAL || sig.is_mono || sig.recv.is_some() || sig.recv_enum.is_some()
        || !requires.is_empty() || !ensures.is_empty() { return None; }
    let arena = &c.program.arena;
    let (Stmt::Defer(block), scheduled) = arena.get_stmt(middle) else { return None };
    let t = row.timeline.as_mut()?;
    let site = t.cleanup?;
    if scheduled.file != site.file || scheduled.start != site.start { return None; }
    let &[close] = block.as_slice() else { return None };
    let Stmt::Expr(close) = *arena.get_stmt(close).0 else { return None };
    let Expr::Call { args, .. } = arena.get_expr(close).0 else { return None };
    let ExprRes::MethodCall { recv, func } = c.expr_res.get(&close)? else { return None };
    let (Expr::Ident(name), site) = arena.get_expr(*recv) else { return None };
    if !args.is_empty() || c.fns[func.0 as usize].name != "close" { return None; }
    if site.file != row.span.file || site.start != row.span.start { return None; }
    let Stmt::Assign { target, value, op: AssignOp::Set } = *arena.get_stmt(init).0 else { return None };
    let Stmt::Expr(call) = *arena.get_stmt(last).0 else { return None };
    let Expr::Call { args, .. } = arena.get_expr(call).0 else { return None };
    let [arg] = args.as_slice() else { return None };
    let (Expr::Ident(moved), at) = arena.get_expr(arg.value) else { return None };
    let (Expr::Ident(bound), _) = arena.get_expr(target) else { return None };
    let ExprRes::Fn(sink) = c.expr_res.get(&call)? else { return None };
    if c.fns.get(sink.0 as usize)?.params.len() != 1 || name != moved || name != bound
        || sig.params.iter().any(|p| &p.0 == name) || at.file != row.span.file || at.start != d.invalidation.start
        || at.end.checked_sub(at.start)? as usize != name.len() { return None; }
    let ty = c.ty_of(arg.value);
    let (sid, false, elem) = c.vec_buf_elem(ty)? else { return None };
    let ExprRes::Fn(f) = c.expr_res.get(&value)? else { return None };
    if c.ty_of(value) != ty { return None; }
    take_sdk::audited(c, sm, sid, elem, *f, *func)?;
    t.edit = Some(at);
    row.hint = Some(format!("{name}.take()"));
    Some(())
}

pub(in crate::check::scfg) fn record(c: &Checked, sm: &SourceMap, cfg: &Scfg, d: &Diag, row: &mut crate::span::Diag) {
    let suggest_take = |c, cfg, d, row| certify_take(c, sm, cfg, d, row);
    let Some(events) = row.timeline.as_mut() else { return };
    let owner = if d.kind == DIAG_FIELD_MOVE { field_owner(c, cfg, d).unwrap_or(u64::MAX) } else { root_only(d.owner) };
    let view = matches!(d.kind, DIAG_VIEW_CLOSED | DIAG_VIEW_MOVED | DIAG_VIEW_MUT | DIAG_CLEANUP_MUT);
    let anchor = if view && d.origin.line != 0 { d.origin }
        else if d.invalidation.line != 0 { d.invalidation } else { d.primary };
    events.owner = declaration(c, cfg, owner, anchor);
    events.conditional_close = d.kind == super::call::close_effects::DIAG_CONDITIONAL_CLOSE;
    if matches!(d.kind, DIAG_MOVED | DIAG_CLOSE_MOVED | DIAG_VIEW_MOVED | DIAG_RESERVED_CALL) {
        events.moved = transfer(c, cfg, owner, d.invalidation).or(row.mutation);
    }
    if matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE) && d.origin.line == 0 { events.end = point(d.invalidation); }
    let owner_block = |at| cfg.ops.iter().filter(|o| o.kind == SC_CALL && o.span == at && {
        let args = super::super::args::actual_args(c, o.origin_expr);
        if args.len() != o.target as usize { return false; }
        let mut inputs = args.filter(|a| !crate::check::safety_alias::literal(&c.program.arena, a.expr));
        if o.place != SC_NO { return root_key(cfg, o.place) == d.owner && cfg.places[o.place as usize].projection_len == 0 && inputs.next().is_none(); }
        matches!(c.expr_res.get(&ExprId(o.origin_expr)), Some(ExprRes::Fn(_)))
            && inputs.next().is_some_and(|a| matches!(c.program.arena.get_expr(a.expr).0, Expr::Ident(_))
                && alias::expr_key(c, cfg, a.expr, 0) == d.owner) && inputs.next().is_none()
    }).map(|o| o.block).reduce(|_, _| SC_NO);
    let distinct = |s: &Span| s.file != row.span.file || s.start != row.span.start;
    if matches!(d.kind, DIAG_FIELD_MOVE | DIAG_PLACE_MOVE | DIAG_GLOBAL_MOVE | DIAG_CAPTURE_MOVE) {
        events.moved = Some(row.span);
    }
    // An implicit close of a partial owner is reported at its binding. The
    // field close is the conflicting operation. An explicit second close
    // has its own primary and no binding.
    if d.kind == DIAG_DBL_CLOSE && d.place == owner && d.origin.line != 0 && d.primary == d.origin
        && let Some(site) = row.mutation.filter(distinct)
    {
        events.borrow = element_borrow(c, cfg, owner, d.invalidation);
        events.conflict = Some(site);
        events.cleanup = managed(c, cfg, owner);
        events.partial_close = events.cleanup.is_none();
        return;
    }
    if view || matches!(d.kind, DIAG_RESERVED_CALL | DIAG_ALIAS_MUT) {
        events.borrow = row.binding.filter(distinct);
        if view { events.end = events.moved.or(row.mutation).filter(distinct); }
        if d.iteration_read {
            let mut sites = cfg.ops.iter().filter(|op| op.kind == SC_CALL && op.subkind == 4 && op.span == d.primary)
                .map(|op| c.program.arena.exprs.get(op.origin_expr as usize).map(|e| e.1));
            let cursor = sites.next().flatten().filter(|s| s.file.0 == d.primary.file && s.start > d.primary.start
                && sites.all(|p| p.is_some_and(|t| t.file == s.file && t.start == s.start)));
            if d.origin == d.primary { events.borrow = cursor; }
            if let (Some(site), Some(b), Some(end)) = (cursor, events.borrow, events.end) {
                events.iteration = b.file == site.file && b.start == site.start
                    && end.file == site.file && site.start < end.start;
            }
        }
    }
    if d.kind == DIAG_VIEW_MUT && root_kind(d.place) == SC_ROOT_LOCAL
        && let Some(id) = creator(cfg, d.place, d.primary).checked_sub(2)
        && let Some(ScfgOp { kind: SC_ASSIGN, subkind: 1, origin_expr, .. }) = cfg.ops.get(id as usize)
        && let Some((_, rhs)) = c.program.arena.exprs.get(*origin_expr as usize)
        && rhs.file.0 == d.origin.file && rhs.start == d.origin.start
        && !cfg.ops.iter().any(|o| o.kind == SC_BORROW && root_key(cfg, o.place) == d.place)
        && let Some(first) = cfg.ops[..id as usize].iter().find(|o| o.kind == SC_ASSIGN && place_key(cfg, o.dst) == d.place)
    {
        events.binding = point(first.span);
    } else if d.kind == DIAG_VIEW_MUT && events.owner.is_some() && d.place != d.owner
        && owner_block(d.origin).is_some_and(|b| b != SC_NO && owner_block(d.invalidation) == Some(b)) {
        // The ordinary diagnostic names the holder's binding even after a replacement.
        events.binding = cfg.ops.iter().find(|o| o.kind == SC_MOVE && o.target == 0
            && root_key(cfg, o.dst) == d.place && cfg.places.get(o.dst as usize).is_some_and(|p| p.projection_len == 0))
            .and_then(|o| point(o.span)).or_else(|| declaration(c, cfg, d.place, d.primary));
    }
    if d.kind == DIAG_ALIAS_MUT {
        if let Some(first) = events.borrow {
            // A later argument invalidated an earlier operand during evaluation.
            events.conflict = row.mutation.filter(|s| s.file != first.file || s.start != first.start);
        } else if row.binding.is_none() && let Some((key, first, second)) = alias(c, cfg, d) {
            events.owner = declaration(c, cfg, key, d.primary);
            events.borrow = Some(first);
            events.conflict = Some(second);
        }
    }
    if (view && d.kind != DIAG_CLEANUP_MUT) || matches!(d.kind, DIAG_MOVED | DIAG_CLOSE_MOVED
        | DIAG_DBL_CLOSE | DIAG_CLOSED | DIAG_ALIAS_MUT | DIAG_RESERVED_CALL)
    {
        events.close_moved = d.kind == DIAG_CLOSE_MOVED;
        events.cleanup = scheduled(cfg, d.primary);
        if matches!(d.kind, DIAG_MOVED | DIAG_CLOSE_MOVED) && events.cleanup.is_some() { suggest_take(c, cfg, d, row); }
    } else if d.kind == DIAG_MANAGED_CLOSE {
        events.cleanup = managed(c, cfg, owner);
    } else if d.kind == DIAG_FIELD_MOVE && d.primary == d.origin && d.primary == d.invalidation {
        // A rejected field move names its distinct binding when known.
        row.binding = events.owner.filter(distinct);
    } else if row.code == "E123" && row.binding.is_some() && d.invalidation == d.primary
        && cfg.ops.iter().any(|op| op.kind == SC_DROP && op.subkind == 1 && op.span == d.origin)
    {
        events.cleanup = row.binding;
    }
}
