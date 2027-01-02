//! Loans live during argument evaluation and across loop back edges.
use super::*;
use crate::check::{fstr, implicit::borrowed_format};

// A sibling can mutate a hidden closure argument or a global borrowed earlier in the call.
// The invalidating operation must follow this argument's evaluation in this call.
fn sibling(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, pid: u32, row: &Diag) -> bool {
    let key = place_key(cfg, pid);
    if root_kind(key) != SC_ROOT_TEMP || st.current_op == 0 { return false; }
    let end = st.current_op as usize - 1;
    let Some(ops) = cfg.ops.get(..end) else { return false };
    let Some(d) = st.deps.iter().find(|d| d.place == key && d.generation != 0 && d.origin == row.origin) else { return false };
    if !d.lifetime() || d.reset_op == 0 { return false; }
    let index = d.reset_op as usize - 1;
    let Some(step) = ops.get(index) else { return false };
    if step.kind != SC_CALL || step.span != row.invalidation { return false; }
    let Some((Expr::Call { callee, .. }, _)) = c.program.arena.exprs.get(step.origin_expr as usize) else { return false };
    if root_kind(d.target) != SC_ROOT_GLOBAL && !matches!(c.types.get(c.ty_of(*callee)), Ty::Closure { .. }) { return false; }
    ops.iter().rposition(|o| o.dst == op.src || o.dst == pid)
        .is_some_and(|i| i < index && ops[i].dst == pid)
}

fn scalar_result(c: &Checked, eid: u32) -> bool {
    direct_call_id(c, eid).is_some_and(|f| fstr::independent_result(&c.types, &c.fns[f as usize]))
}

fn format_escape(cfg: &Scfg, st: &State, op: ScfgOp, id: ExprId, scalar: bool, key: u64, out: &mut Vec<Diag>) {
    let kind = if scalar { DIAG_FORMAT } else { DIAG_FORMAT_RESULT };
    let site = cfg.ops[..st.current_op as usize].iter().rev()
        .find(|o| o.kind == SC_CALL && o.origin_expr == id.0).map_or(op.span, |o| o.span);
    if !out.iter().any(|d| matches!(d.kind, DIAG_FORMAT | DIAG_FORMAT_RESULT) && d.primary == site) {
        out.push(diag(kind, cfg, key, site, site, site));
    }
}

// Check typed stores in argument order, before temporary cleanup runs in reverse.
fn retained(c: &Checked, sum: &Summary, eid: u32, index: usize, scalar: bool) -> bool {
    let slot = actual_args(c, eid).nth(index).and_then(|a| a.param).unwrap_or(index) + 1;
    let effect = sum.slot_facts(call_summary(c, sum, eid), slot);
    effect.glob_p || (!scalar && (effect.ret_b || effect.ret_a || effect.mut_p || effect.close_p))
        || super::super::super::summary::call_store_edges(c, sum, eid).iter().any(|e| e.src_slot as usize == slot)
}

// A temporary receiver and a borrowed formatted buffer share the call's cleanup.
// Only a read-only borrow with no sibling ownership transfer can use that plan.
fn borrowed_arg(c: &Checked, cfg: &Scfg, facts: &Facts, sum: &Summary, op: ScfgOp) -> bool {
    let Some(ExprRes::MethodCall { func, recv, .. }) = c.expr_res.get(&ExprId(op.origin_expr)) else { return false };
    let ty = c.ty_of(*recv);
    if ty == crate::check::fx::NO_TY || !facts.owns(ty) || expr_key(c, cfg, *recv, 0) != u64::MAX { return false; }
    if !fstr::independent_result(&c.types, &c.fns[func.0 as usize]) { return false; }
    let effects = call_summary(c, sum, op.origin_expr);
    for (i, arg) in actual_args(c, op.origin_expr).enumerate() {
        if borrowed_format(&c.program.arena, arg.expr).is_some() {
            let effect = sum.slot_facts(effects, arg.param.unwrap_or(i) + 1);
            if effect.mut_p || effect.scalar_mut || effect.close_p || effect.glob_p { return true; }
        } else {
            let ty = c.ty_of(arg.expr);
            if ty != crate::check::fx::NO_TY && facts.owns(ty) { return true; }
        }
    }
    false
}

pub(super) fn arguments(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, op: ScfgOp, out: &mut Vec<Diag>) {
    if st.trust != 0 || op.target == 0 { return; }
    let args = match c.program.arena.exprs.get(op.origin_expr as usize) {
        Some((Expr::Call { args, .. }, _)) => args.as_slice(),
        _ => &[],
    };
    if root_kind(root_key(cfg, op.place)) == SC_ROOT_TEMP && args.iter().any(|a| borrowed_format(&c.program.arena, a.value).is_some())
        && borrowed_arg(c, cfg, facts, sum, op) {
        out.push(diag(DIAG_FORMAT_BORROW, cfg, place_key(cfg, op.place), op.span, op.span, op.span));
    }
    let mut rows = Vec::new();
    for i in 0..op.target {
        let Some(&pid) = cfg.values.get(op.aux as usize + i as usize) else { break };
        if !c.format_views.is_empty() && let Some(arg) = args.get(i as usize) && matches!(c.program.arena.get_expr(arg.value).0, Expr::FStr(_))
            && let Some(&raw) = c.format_views.get(&arg.value) {
            let scalar = scalar_result(c, op.origin_expr);
            if raw || retained(c, sum, op.origin_expr, i as usize, scalar) {
                format_escape(cfg, st, op, arg.value, scalar, place_key(cfg, pid), out);
            }
        }
        if i + 1 == op.target {
            check_read(cfg, st, pid, op.span, true, out);
            break;
        }
        check_read(cfg, st, pid, op.span, true, &mut rows);
        for mut row in rows.drain(..) {
            if diagnostic_sites::redundant_expiry_read(out, &row) { continue; }
            if row.kind == DIAG_VIEW_MUT && sibling(c, cfg, st, op, pid, &row) {
                row.kind = DIAG_ALIAS_MUT;
            }
            emit(out, row);
        }
    }
}

// A joined owner carries the selected value without a loan of its slot.
// Follow only the copies feeding the cursor, preserving projected fields.
fn iterator_sources(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, dst: u64) {
    let Some(end) = st.current_op.checked_sub(1) else { return };
    let Some(ops) = cfg.ops.get(op.aux as usize..end as usize) else { return };
    if op.src >= op.dst || op.dst as usize >= cfg.places.len()
        || ops.last().is_some_and(|step| step.kind == SC_CALL && step.dst == op.src) { return; }
    // The expression's result is allocated first and its cursor last.
    let mut sources = vec![u64::MAX; (op.dst - op.src) as usize];
    sources[0] = place_key(cfg, op.src);
    for step in ops.iter().rev() {
        if !matches!(step.kind, SC_COPY | SC_BORROW | SC_ASSIGN) || step.src == SC_NO || !(op.src..op.dst).contains(&step.dst) { continue; }
        let wanted = sources[(step.dst - op.src) as usize];
        if wanted == u64::MAX || cfg.blocks[step.block as usize].first_live >= st.current_op { continue; }
        let key = place_key(cfg, step.dst);
        if step.kind != SC_COPY {
            let Some((expr, _)) = c.program.arena.exprs.get(step.origin_expr as usize) else { continue };
            if !matches!((step.kind, expr), (_, Expr::Cast { .. }) | (SC_BORROW, Expr::AddrOf(_))) { continue; }
        }
        // A pointer expression captures its address before the alternatives merge.
        if expr_ty(c, step.origin_expr).is_some_and(|ty| matches!(c.types.get(ty), Ty::Ptr { .. })) {
            let mut found = false;
            for j in 0..st.deps.len() {
                let d = st.deps[j];
                if d.place != key || !d.address || !d.physical() { continue; }
                let Some(target) = copy_dep_place(wanted, d.target, key) else { continue };
                let _ = add_dep(st, Dep { place: dst, target, origin: op.span, ..Dep::default() });
                found = true;
            }
            if found { continue; }
        }
        let mut base = place_key(cfg, step.src);
        if let Some(ExprRes::FieldAccess(_, field)) = c.expr_res.get(&ExprId(step.origin_expr)) {
            base = compose_field(base, *field as u64);
        }
        let Some(target) = copy_dep_place(wanted, base, key) else { continue };
        if root_kind(target) == SC_ROOT_TEMP {
            if (op.src..op.dst).contains(&step.src) { sources[(step.src - op.src) as usize] = target; }
        }
        else { let _ = add_dep(st, Dep { place: dst, target, origin: op.span, ..Dep::default() }); }
    }
}

fn iterator_backing(st: &mut State, dst: u64, key: u64) {
    let evaluated = !st.saturated && root_kind(key) == SC_ROOT_TEMP && root_only(key) == key;
    if evaluated && let Some(pointee) = assign::local_address(&st.deps, key)
        && pointee == root_only(pointee) && st.source_deps(key).nth(1).is_none() {
        // The cursor holds the address. The copied item carries the vector's contents.
        copy_backing_at(st, dst, pointee, 0, false);
        return;
    }
    let count = st.deps.len();
    copy_backing_at(st, dst, key, 0, false);
    if !evaluated { return; }
    // Conditional addresses can also supply elements. Keep the existing fallback loans.
    for i in 0..count {
        let d = st.deps[i];
        if d.place == key && d.address && d.kind == 1 && d.generation == 0 && d.physical() && d.storage.is_none()
            && root_kind(d.target) == SC_ROOT_LOCAL && d.target == root_only(d.target) {
            copy_backing_at(st, dst, d.target, 0, true);
        }
    }
}

pub(super) fn iterator(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) {
    let dk = place_key(cfg, op.dst);
    let vb = expr_ty(c, op.origin_expr).and_then(|ty| c.vec_buf_elem(ty));
    let view = vb.is_some_and(|(_, _, elem)| is_view_ty(c, elem) && !facts.owns(elem));
    // The cursor borrows the container. Only the element's own backing is copied out.
    if op.subkind == 3 {
        if emit_it && op.flags & 1 != 0 {
            emit(out, diag(DIAG_ITER_MOVE, cfg, dk, op.span, op.span, op.span));
        }
        if dk == u64::MAX { return; }
        st.clear_deps(dk);
        if vb.is_some() {
            // Skip the evaluated temporary. A known local pointer can be rebound once
            // the loop has saved the base and length of the original allocation.
            let id = ExprId(op.origin_expr);
            let keys = slot_keys(c, cfg, st, op.src, Some(id));
            if keys.len() == 1 && expr_key(c, cfg, id, 0) == u64::MAX { iterator_sources(c, cfg, st, op, dk); }
            let indirect = keys.len() > 2 && assign::local_address(&st.deps, root_only(keys[1])).is_some()
                && keys[1] == expr_key(c, cfg, id, 0);
            for target in keys.into_iter().skip(if indirect { 2 } else { 1 }) {
                let _ = add_dep(st, Dep { place: dk, target, origin: op.span, ..Dep::default() });
            }
        }
        if view {
            let item = compose_field(dk, 0);
            if vb.is_some_and(|(_, pointer, _)| pointer) { iterator_backing(st, item, place_key(cfg, op.src)); }
            else { copy_backing(cfg, st, item, op.src, 0); }
        } else { prop_slot(cfg, st, dk, op.src, op.span, 0, false, false); }
        return;
    }
    check_read(cfg, st, op.src, op.span, emit_it, out);
    let src = place_key(cfg, op.src);
    let item = if vb.is_some() { compose_field(src, 0) } else { src };
    if view && emit_it && st.trust == 0 { check_loans(cfg, st, item, op.span, out); }
    if dk != u64::MAX { st.copy_deps(dk, item); }
}

pub(in super::super) fn escape(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, src: Option<ExprId>,
    (key, origin): (u64, ScfgSpan), out: &mut Vec<Diag>) {
    if let Some(id) = src.filter(|id| c.format_views.contains_key(id)) {
        format_escape(cfg, st, op, id, scalar_result(c, op.origin_expr), key, out);
    } else if !(op.kind == SC_DROP && st.deps.iter().find(|d|
        d.lifetime() && root_only(d.target) == key && root_kind(d.place) != SC_ROOT_TEMP)
        .is_some_and(|d| d.target == key && d.origin == origin && !d.conditional
            && (diagnostic_sites::temporary_view(cfg, st.current_op, (key, origin), op.span, Some(d.place), out)
                || diagnostic_sites::retained_temporary(cfg, st, st.current_op, *d, op.span, out)))) {
        emit(out, diag(DIAG_ESCAPE, cfg, key, op.span, origin, op.span));
    }
}

pub(in super::super) fn group_reports(cfg: &Scfg, rows: &mut Vec<Diag>, arg: impl Fn(&ScfgOp) -> Option<u32>) {
    let formatted = |d: &Diag| matches!(d.kind, DIAG_FORMAT | DIAG_FORMAT_RESULT);
    let mut n = 0;
    for i in 0..rows.len() {
        let d = &rows[i];
        if diagnostic_sites::redundant_view(cfg, rows, n, d) { continue; }
        if d.kind == DIAG_ESCAPE && rows[..n].iter().any(|r| formatted(r) && r.primary == d.origin) { continue; }
        if d.kind == DIAG_VIEW_MUT && !d.iteration_read && cfg.ops.iter().rev().scan(d.place, |key, o| {
            if root_kind(*key) != SC_ROOT_TEMP { return None; }
            if o.kind == SC_CALL && o.subkind == 0 && place_key(cfg, o.dst) == *key { *key = place_key(cfg, arg(o)?); }
            Some((*key, o))
        }).any(|(key, o)| o.kind == SC_COPY && o.subkind == 0 && [o.src, SC_NO].contains(&o.place)
            && o.span.file == d.primary.file && o.span.start > d.primary.start && place_key(cfg, o.dst) == key
            && ![key, d.place].contains(&place_key(cfg, o.src))
            && rows.contains(&Diag { place: place_key(cfg, o.src), primary: o.span, ..*d })) { continue; }
        if n != i { rows.swap(i, n); }
        n += 1;
    }
    rows.truncate(n);
}

// A record can transfer by value. Its backing still needs an escape check.
pub(super) fn consumed(c: &Checked, facts: &Facts, st: &State, eid: u32, arg: super::super::super::args::ActualArg, key: u64) -> bool {
    let ty = c.ty_of(arg.expr);
    if !facts.moves(ty) || !matches!(c.types.get(ty), Ty::Struct(_)) { return false; }
    let Some((Expr::Call { callee, .. }, _)) = c.program.arena.exprs.get(eid as usize) else { return false };
    if matches!(c.types.get(c.ty_of(*callee)), Ty::Closure { .. }) {
        return super::super::super::args::parameter_ty(c, eid, arg.param) == Some(ty)
            && !st.source_deps(key).any(|d| d.lifetime() && local_temp(d.target));
    }
    let Some(ExprRes::Fn(fid)) = super::super::super::summary::resolved_call(c, eid) else { return false };
    let Some(param) = arg.param else { return false };
    !st.saturated && key == root_only(key) && !st.source_deps(key).any(|d| d.lifetime())
        && super::super::super::summary_ast::global_vector_move(c, *fid, param, ty)
}

// Only the pointer used to reach an inline receiver is active during this call.
pub(super) fn field_handle(c: &Checked, recv: Option<ExprId>, key: u64) -> u64 {
    if root_kind(key) != SC_ROOT_LOCAL || field_tag(key) == 0 || key & (1 << 52) != 0 { return u64::MAX; }
    let Some(id) = recv else { return u64::MAX };
    let Expr::Field { base, .. } = *c.program.arena.get_expr(id).0 else { return u64::MAX };
    if matches!(c.types.get(c.ty_of(id)), Ty::Struct(_))
        && matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
        && matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. }) { root_only(key) }
    else { u64::MAX }
}

pub(super) fn scalar_receiver(c: &Checked, st: &mut State, span: ScfgSpan, recv: Option<ExprId>,
                              keys: &[u64], fields: u64, owner: u64) {
    if fields & (1 << 63) != 0 {
        for &key in keys { scalar_write(st, key, span, [u64::MAX, owner]); }
        return;
    }
    let handle = field_handle(c, recv, keys[0]);
    for &key in keys {
        let mut bits = fields;
        while bits != 0 {
            let field = bits.trailing_zeros();
            bits &= bits - 1;
            scalar_write(st, compose_field(key, u64::from(field)), span, [handle, owner]);
        }
    }
}

pub(in super::super) fn scalar_write(st: &mut State, target: u64, span: ScfgSpan, handles: [u64; 2]) {
    let mut hit = false;
    for d in &mut st.deps {
        if !d.epoch && (d.kind == 3 || field_tag(d.target) == 0) { continue; }
        // A strict descendant write preserves this address. Other aliases still observe the write.
        let mut loan = *d;
        if handles.contains(&d.place) && d.kind == 0 && !d.epoch { loan.address = true; }
        if invalidated(loan, target) { d.invalidate(st.current_op); hit = true; }
    }
    if hit { let _ = add_event(&mut st.inval, root_only(target), span); }
}
