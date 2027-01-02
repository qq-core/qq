//! Close effects on pointer receivers and their aliased owners.
use super::*;
#[path = "close/table.rs"]
mod table;
use call::close_effects::{record_close, report_managed};

fn mark_closed(cfg: &Scfg, st: &mut State, key: u64, span: ScfgSpan, emit_it: bool, out: &mut Vec<Diag>) {
    if emit_it && st.trust == 0
        && let Some(previous) = event(&st.closed, key).map(|i| st.closed[i].span).or_else(|| storage::closed_target(st, key))
        && previous != span {
        emit(out, diag(DIAG_DBL_CLOSE, cfg, key, span, ScfgSpan::default(), previous));
    }
    let _ = add_event(&mut st.closed, key, span);
    st.end_lifetime(key, span);
}

fn report_invalid_close(cfg: &Scfg, key: u64, span: ScfgSpan, previous: ScfgSpan, (read, close): (u8, u8),
        direct: bool, out: &mut Vec<Diag>) {
    let row = diag(close, cfg, key, span, ScfgSpan::default(), previous);
    let site = |s: ScfgSpan| (s.file, s.line, s.col);
    let receiver = |d: &Diag| d.kind == read && d.place == key
        && site(d.primary) == site(span) && d.invalidation == previous;
    if !direct && read == DIAG_MOVED {
        // Keep the named receiver even when another exit revisits this field close.
        if out.iter().rev().any(receiver) { return; }
    } else if out.last().is_some_and(receiver) {
        out.pop();
    }
    diagnostic_sites::emit_exact(out, row);
}

fn pointer_depth(c: &Checked, mut ty: crate::types::TyId) -> usize {
    let mut depth = 0;
    while let Ty::Ptr { inner, .. } = *c.types.get(ty) {
        ty = inner;
        depth += 1;
    }
    depth
}

fn pointer_source(c: &Checked, cfg: &Scfg, op: ScfgOp, subject: ExprId) -> u64 {
    let mut source = subject;
    while let Expr::Deref(base) = c.program.arena.get_expr(source).0 {
        source = *base;
    }
    let key = cfg.expr_places.get(&source.0).map(|&place| place_key(cfg, place))
        .unwrap_or_else(|| alias::expr_key(c, cfg, source, 0));
    if key == u64::MAX { place_key(cfg, op.place) } else { key }
}

fn explicit_pointer_deref(c: &Checked, subject: ExprId) -> bool {
    let Expr::Deref(source) = c.program.arena.get_expr(subject).0 else { return false };
    let mut source = *source;
    while let Expr::Deref(base) = c.program.arena.get_expr(source).0 { source = *base; }
    pointer_depth(c, c.ty_of(source)) != 0
}

#[allow(clippy::too_many_arguments)]
fn close_alias_chain(cfg: &Scfg, st: &mut State, deps: &[Dep], start: u64, receiver: u64, root: u64, subject: u64,
    span: ScfgSpan, emit_it: bool, out: &mut Vec<Diag>) {
    let mut frontier = Vec::new();
    for seed in [start, receiver, subject] {
        if seed != u64::MAX && !frontier.contains(&seed) { frontier.push(seed); }
    }
    if root != u64::MAX && root_only(start) != root_only(root) && !frontier.contains(&root) { frontier.push(root); }
    let mut index = 0;
    while index < frontier.len() {
        let current = frontier[index]; index += 1;
        let current_root = root_only(current);
        let exact = current != current_root && deps.iter().any(|d| d.place == current && d.closes_target());
        for dep in deps {
            let same = dep.place == current;
            let descendant = !exact && root_only(dep.place) == current_root;
            if (!same && !descendant) || !dep.closes_target() || dep.storage.is_some()
                || dep.target == dep.place || dep.target == root { continue; }
            if report_managed(cfg, st, dep.target, span, emit_it, out) { record_close(st, dep.target, span, true); }
            else { mark_closed(cfg, st, dep.target, span, emit_it, out); }
            if !frontier.contains(&dep.target) { frontier.push(dep.target); }
        }
    }
}

fn target_subject(c: &Checked, op: ScfgOp) -> Option<ExprId> {
    call::receiver(c, op).or_else(|| super::super::super::args::actual_args(c, op.origin_expr).next().map(|a| a.expr))
}

pub(in crate::check::scfg) fn fixed_close_owner(c: &Checked, cfg: &Scfg, at: u32, op: ScfgOp) -> Option<u64> {
    table::owner(c, cfg, at, op, target_subject(c, op)?)
}

// Walk only the pointer loads in the receiver. Data borrowed by the selected
// record stays alive unless its own close method also closes that field.
fn selected(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, subject: ExprId) -> Option<(Vec<u64>, usize, bool)> {
    let ty = c.ty_of(subject);
    let ptr = matches!(c.types.get(ty), Ty::Ptr { .. });
    let ty = match *c.types.get(ty) { Ty::Ptr { inner, .. } => inner, _ => ty };
    if !matches!(c.types.get(ty), Ty::Struct(_) | Ty::Enum(_)) { return None; }
    // drop_val(&owner) already names the owner in the lowered place.
    let addressed = call::receiver(c, op).is_none() && matches!(c.program.arena.get_expr(subject).0, Expr::AddrOf(_));
    assign::selection(c, cfg, &st.deps, op.place, true, ptr && !addressed)
}

fn close_selected(cfg: &Scfg, st: &mut State, op: ScfgOp, mask: u64, (keys, definite): (&[u64], bool),
        emit_it: bool, out: &mut Vec<Diag>) {
    let tk = place_key(cfg, op.place);
    let mut extra = Vec::new();
    for &key in keys {
        if key != tk && root_kind(key) != SC_ROOT_TEMP {
            if definite && report_managed(cfg, st, key, op.span, emit_it, out) { record_close(st, key, op.span, true); }
            else { mark_closed(cfg, st, key, op.span, emit_it, out); }
            if definite && key == root_only(key) && root_kind(key) == SC_ROOT_LOCAL { st.vacate(key); }
        }
        if mask != 0 && let Some(owner) = drop_mut::targets(cfg, st, key, mask, &mut extra) && emit_it {
            emit(out, diag(DIAG_BORROW_CLEANUP, cfg, owner, op.span, ScfgSpan::default(), ScfgSpan::default()));
        }
    }
    for key in extra { mark_closed(cfg, st, key, op.span, emit_it, out); }
}

fn managed_binding_span(c: &Checked, cfg: &Scfg, op: ScfgOp, key: u64) -> ScfgSpan {
    let (crate::ast::Stmt::UseBind { value, .. }, _) = c.program.arena.get_stmt(crate::ast::StmtId(op.aux)) else {
        return op.span;
    };
    cfg.ops.iter().find(|o| o.kind == SC_COPY && o.place == SC_NO && o.origin_expr == value.0
        && place_key(cfg, o.dst) == key).map_or(op.span, |o| o.span)
}

// Resolve the copied binding at cleanup, even if its initializer now names a different owner.
pub(super) fn managed_pointer(c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) {
    let Some(fid) = c.stmt_close.get(&crate::ast::StmtId(op.aux)) else { return };
    let effects = sum.fns[fid.0 as usize];
    drop_mut::writes(st, effects.glob_mut);
    if let Some((keys, first, definite)) = assign::selection(c, cfg, &st.deps, op.place, true, true) {
        if emit_it && !definite && captured_close::ambiguous_targets(cfg, st, &keys, first) {
            let key = place_key(cfg, op.place);
            let span = managed_binding_span(c, cfg, op, key);
            let item = diag(captured_close::DIAG_AMBIGUOUS_CLOSE, cfg, key, span,
                ScfgSpan::default(), ScfgSpan::default());
            diagnostic_sites::emit_exact(out, item);
        }
        close_selected(cfg, st, op, effects.close_borrow, (&keys[first..], definite), emit_it, out);
    } else {
        let key = place_key(cfg, op.place);
        let deps = st.deps.clone();
        close_alias_chain(cfg, st, &deps, key, key, key, key, op.span, emit_it, out);
    }
}

#[allow(clippy::too_many_arguments)]
pub(super) fn run(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, mask: u64, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) {
    let subject = target_subject(c, op);
    if captured_close::check(c, cfg, st, op.place, subject, op.span, emit_it, out) { return; }
    let owned = storage::close(c, cfg, st, op, emit_it, out);
    let tk = place_key(cfg, op.place); let trk = root_key(cfg, op.place);
    let Some(place) = cfg.places.get(op.place as usize) else { return };
    let projections = &cfg.projections[place.projection_start as usize..(place.projection_start + place.projection_len) as usize];
    let has_index = projections.iter().any(|p| p.kind == SC_PROJ_INDEX);
    let pointer_close = subject.is_some_and(|id| matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. }));
    // Method resolution can type an explicit dereference receiver as the pointee.
    let pointer_alias = pointer_close || subject.is_some_and(|id| explicit_pointer_deref(c, id));
    let borrowed = subject.and_then(|id| c.vec_buf_elem(c.ty_of(id)))
        .is_some_and(|(_, _, elem)| facts.escape(elem) && !facts.owns(elem));
    let prior_closes = st.closed.len();
    let selection = subject.filter(|_| !owned && !has_index).and_then(|id| selected(c, cfg, st, op, id));
    if let Some((keys, first, definite)) = &selection {
        if emit_it && st.trust == 0 && !st.closed.is_empty() && *first == 1 && keys.as_slice() == [trk, tk]
            && let Some(source) = subject
            && let Some(at) = drop_mut::generated_partial(c, cfg, st, op, tk, source, &keys[..*first]) {
            emit(out, diag(DIAG_DBL_CLOSE, cfg, tk, op.span, ScfgSpan::default(), at));
        }
        close_selected(cfg, st, op, mask, (&keys[*first..], *definite), emit_it, out);
        if root_kind(trk) == SC_ROOT_TEMP { return; }
    }
    if tk != u64::MAX && root_kind(trk) != SC_ROOT_TEMP && !has_index {
        let reported = projections.is_empty() && report_managed(cfg, st, tk, op.span, emit_it, out);
        if !reported && emit_it && st.trust == 0 {
            let ci = event(&st.closed, tk).or_else(|| (trk != tk).then(|| event(&st.closed, trk)).flatten());
            let previous = ci.map(|i| st.closed[i].span).or_else(|| storage::closed_target(st, tk));
            let direct = tk == trk && projections.is_empty();
            if let Some(previous) = previous && previous != op.span {
                report_invalid_close(cfg, trk, op.span, previous, (DIAG_CLOSED, DIAG_DBL_CLOSE), direct, out);
            } else if let Some(i) = event(&st.moved, tk).or_else(|| (trk != tk).then(|| event(&st.moved, trk)).flatten()) {
                report_invalid_close(cfg, trk, op.span, st.moved[i].span, (DIAG_MOVED, DIAG_CLOSE_MOVED), direct, out);
            } else if tk == trk && let Some(e) = st.closed[..prior_closes].iter().find(|e| root_only(e.key) == trk && field_tag(e.key) != 0) {
                emit(out, diag(DIAG_DBL_CLOSE, cfg, trk, op.span, ScfgSpan::default(), e.span));
            }
        }
        record_close(st, tk, op.span, reported);
        if selection.is_some() || borrowed && !pointer_alias { return; }
        let deps = st.deps.clone();
        let exact = tk != trk && deps.iter().any(|d| d.place == tk && d.closes_target());
        if !owned && pointer_alias {
            if let Some(subject) = subject {
                let start = pointer_source(c, cfg, op, subject);
                let subject_key = alias::expr_key(c, cfg, subject, 0);
                close_alias_chain(cfg, st, &deps, start, tk, trk, subject_key, op.span, emit_it, out);
            }
        } else if !owned {
            if !exact && projections.last().is_some_and(|p| p.kind == SC_PROJ_FIELD) {
                for d in &deps {
                    if d.place != trk || d.target == trk || !d.closes_target() || d.storage.is_some() { continue; }
                    let field = copy_dep_place(tk, d.target, trk).unwrap_or(d.target | (1 << 52));
                    mark_closed(cfg, st, field, op.span, emit_it, out);
                    for child in &deps {
                        if child.place == field && child.target != field && child.closes_target() {
                            mark_closed(cfg, st, child.target, op.span, false, out);
                        }
                    }
                }
            }
            if tk == trk {
                for d in &deps {
                    if d.place != tk || d.target == tk || d.target == trk || !d.closes_target() || d.storage.is_some() { continue; }
                    mark_closed(cfg, st, d.target, op.span, emit_it, out);
                    for child in &deps {
                        if child.place == d.target && child.target != d.target && child.closes_target() {
                            mark_closed(cfg, st, child.target, op.span, false, out);
                        }
                    }
                }
            }
        }
    } else if tk != u64::MAX && root_kind(trk) == SC_ROOT_TEMP && !has_index && !owned && pointer_alias {
        if let Some(subject) = subject {
            let deps = st.deps.clone();
            let start = pointer_source(c, cfg, op, subject);
            let subject_key = alias::expr_key(c, cfg, subject, 0);
            close_alias_chain(cfg, st, &deps, start, tk, trk, subject_key, op.span, emit_it, out);
        }
    } else if tk != u64::MAX && has_index && !owned {
        if let Some(key) = subject.and_then(|id| table::owner(c, cfg, st.current_op, op, id)) {
            close_selected(cfg, st, op, mask, (&[key], true), emit_it, out);
            return;
        }
        if let Some(keys) = subject.and_then(|id| table::pointer_targets(c, st, tk, id)) {
            if emit_it && st.trust == 0 && captured_close::ambiguous_targets(cfg, st, &keys, 0) {
                emit(out, diag(captured_close::DIAG_AMBIGUOUS_CLOSE, cfg, tk, op.span,
                    ScfgSpan::default(), ScfgSpan::default()));
            }
            close_selected(cfg, st, op, mask, (&keys, false), emit_it, out);
            return;
        }
        let index = projections.iter().filter(|p| p.kind == SC_PROJ_INDEX).filter_map(|p| {
            match c.program.arena.exprs.get(p.value as usize) { Some((Expr::Int(n), _)) => Some(*n), _ => None }
        }).next_back();
        let field = index.map(|i| compose_field(trk, i));
        let deps = st.deps.clone();
        for d in deps {
            if (field.map_or_else(|| root_only(d.place) == trk, |field| d.place == field)) && d.target != trk && d.closes_target() {
                mark_closed(cfg, st, d.target, op.span, false, out);
            }
        }
    }
}
