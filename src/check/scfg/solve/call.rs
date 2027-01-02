//! Call provenance, mutation and storage effects for the Safety CFG solver.
use super::*;
pub(super) use receiver::{cell_reads, slot};
pub(super) use effect::record_field;
mod receiver;
mod receiver_write;
mod field_address;
use receiver::{receiver_keys, slot_keys};
mod reserved;
pub(super) mod loans;
pub(super) mod close_effects;
mod store;
mod vec_storage;
mod parameter;
pub(super) mod element_address;
#[cfg(test)]
mod arena_tests;
use super::alias::{check_alias, expr_key};
use super::super::summary::{body_summary, call_intra_edges, direct_call_id, vec_op, VecOp};
use super::super::args::actual_args;

#[allow(clippy::too_many_arguments)]
pub(super) fn prop_slot(cfg: &Scfg, st: &mut State, dst: u64, src_pid: u32, span: ScfgSpan, kind: u8, allow_temp: bool, exact_address: bool) {
    if dst == u64::MAX || src_pid == SC_NO || src_pid as usize >= cfg.places.len() { return; }
    let sk = place_key(cfg, src_pid);
    let deps: Vec<_> = st.source_deps(sk).copied().collect();
    // Other fields may carry external loans alongside the projected temporary owner.
    let projected = allow_temp && root_kind(sk) == SC_ROOT_TEMP && cfg.places[src_pid as usize].projection_len != 0;
    if projected || (deps.is_empty() && (allow_temp || root_kind(sk) != SC_ROOT_TEMP)) {
        let _ = add_dep(st, Dep { place: dst, target: sk, origin: span, kind, ..Dep::default() });
    }
    for d in deps { let _ = add_dep(st, Dep { place: dst, kind: if kind == 3 { 3 } else { d.kind }, address: exact_address && d.address, ..d }); }
}
mod effect;
use effect::effect;

#[allow(clippy::too_many_arguments)]
fn store_edge(
    c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, sum: &Summary,
    edge: super::super::summary::StoreEdge, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>,
) {
    let (dst, dst_expr) = slot(c, cfg, op, edge.dst_slot);
    if edge.dst_slot == edge.src_slot {
        store::sibling(c, cfg, st, edge, op, dst, dst_expr);
        return;
    }
    let (src, src_expr) = slot(c, cfg, op, edge.src_slot);
    if src == SC_NO { return; }
    if dst == SC_NO {
        if emit_it && st.trust == 0 && edge.dst_slot == 0 {
            store::hidden_store(c, cfg, st, edge, op, (src, src_expr), out);
        }
        return;
    }
    let dk = place_key(cfg, dst); let sk = place_key(cfg, src);
    if edge.src_slot == 0 && edge.dst_slot == 1 && !edge.arena_src && !edge.borrow_src
        && dst_expr.is_some_and(|id| store::byte_sink::isolated(c, cfg, st, op, edge.fid, id, dk)) { return; }
    if edge.dst_slot == 0 && edge.src_slot == 1 && !edge.arena_src && !edge.borrow_src
        && store::byte_sink::local_receiver(c, cfg, st, facts, op, edge.fid, dk) { return; }
    let local_storage = edge.dst_slot == 0 && vec_storage::local_vector_storage(c, cfg, st, op, dst_expr);
    let old = st.deps.clone();
    let mut content = store::source(c, cfg, &old, src, src_expr, edge.src_path, op.span);
    if edge.order != 0 && direct_call_id(c, op.origin_expr) == Some(edge.fid) {
        content.publish(c, cfg, sum, st.current_op, op.origin_expr, (dst_expr, src_expr));
    }
    // A helper can retain an Arena allocation through a pointer argument without retaining that pointer.
    if edge.arena_src {
        for d in &mut content.deps { d.kind = 3; }
        if content.deps.is_empty() && !content.selected && root_kind(sk) != SC_ROOT_TEMP {
            content.deps.push(Dep { place: sk, target: sk, origin: op.span, kind: 3, ..Dep::default() });
        }
    }
    if edge.dst_slot == 0 && c.fns.get(edge.fid as usize).is_some_and(|f| vec_op(c, f) == VecOp::Extend) {
        content.deps.retain(|d| d.kind != TABLE);
        content.selected = true;
    }
    let installed = !local_storage && store::install(c, cfg, st, &old, edge, op, dst, dst_expr, &content);
    if local_storage || !installed { content.propagate(st, dk, op.span); }
    let mutable_ref = edge.dst_slot == 0 || dst_expr.is_none_or(|id| match c.types.get(c.ty_of(id)) {
        Ty::Ptr { .. } | Ty::Slice { .. } => true,
        Ty::Struct(_) => is_view_expr(c, id.0),
        _ => false,
    });
    let literal = src_expr.is_some_and(|id| matches!(c.program.arena.get_expr(id).0,
        Expr::Str(_) | Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::None));
    if emit_it && st.trust == 0 && mutable_ref && !literal {
        let local = content.deps.iter().find(|d| d.lifetime() && local_temp(d.target)).map(|d| (d.target, d.origin))
            .or_else(|| (content.deps.is_empty() && !content.selected
                && ((root_kind(sk) == SC_ROOT_LOCAL && edge.src_slot == 0)
                    || (root_kind(sk) == SC_ROOT_TEMP && src_expr.is_some_and(|id| matches!(c.program.arena.get_expr(id).0, Expr::FStr(_))))))
                .then_some((sk, op.span)));
        let self_root = (SC_ROOT_PARAM as u64) << 56;
        if let Some((target, origin)) = local
            && !(root_only(dk) == self_root && root_only(target) == self_root) {
            let param_ptr = root_kind(dk) == SC_ROOT_PARAM && (root_only(dk) == self_root || dst_expr.is_none_or(|id|
                matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. } | Ty::Slice { .. })));
            let direct = installed && edge.dst_path == 0 && dst_expr.is_some_and(|id| matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. }));
            let escaped = root_kind(dk) == SC_ROOT_GLOBAL || param_ptr
                || (!local_storage && reach::external(&old, dk, None, direct)
                    && !reach::direct_text_vector(c, cfg, st, facts, &old, (dk, dst_expr), &content.deps)
                    && !vec_storage::local_key_storage(c, cfg, st, op, edge, dst_expr, &content.deps))
                || (edge.dst_slot == 0 && reach::projected_receiver(c, cfg, &old, dst, dst_expr, &content.deps));
            if escaped { loans::escape(c, cfg, st, op, src_expr, (target, origin), out); }
        }
    }
    if local_storage || installed { return; }
    if edge.dst_slot != 0 && old.iter().any(|d| d.place == dk && d.kind >= TABLE) {
        for target in assign::table_targets(&old, dk, true).into_iter().skip(1) {
            content.propagate(st, target, op.span);
        }
    }
    for key in reach::store_targets(c, cfg, &old, dk, dst_expr) { content.propagate(st, key, op.span); }
}
pub(super) fn receiver(c: &Checked, op: ScfgOp) -> Option<ExprId> {
    if op.origin_expr == SC_NO { return None; }
    let Expr::Call { callee, .. } = c.program.arena.get_expr(ExprId(op.origin_expr)).0 else { return None };
    if let Expr::Field { base, .. } = c.program.arena.get_expr(*callee).0 { Some(*base) } else { None }
}

fn non_owning_record(c: &Checked, facts: &Facts, id: ExprId) -> bool {
    let ty = match *c.types.get(c.ty_of(id)) { Ty::Ptr { inner, .. } => inner, _ => c.ty_of(id) };
    matches!(c.types.get(ty), Ty::Struct(_)) && !facts.owns(ty) && !super::copy::inline_storage(c, ty, 0, true)
}

fn materialized_receiver(c: &Checked, mut id: ExprId) -> bool {
    if !matches!(c.types.get(c.ty_of(id)), Ty::Struct(_) | Ty::Enum(_)) { return false; }
    loop {
        match *c.program.arena.get_expr(id).0 {
            Expr::Field { base, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Struct(_)) => id = base,
            Expr::Index { base, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Array { .. }) => id = base,
            Expr::Cast { inner, .. } if c.ty_of(inner) == c.ty_of(id) => id = inner,
            Expr::Deref(_) | Expr::Field { .. } | Expr::Index { .. } => return false,
            _ => return true,
        }
    }
}

mod deps;
use deps::{copy_backing, copy_backing_at, invalidate_loans, swap_deps};

#[allow(clippy::too_many_arguments)]
pub(super) fn transfer_call(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, sum: &Summary,
                             returned: &mut capture::Returned, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) {
    let dk = place_key(cfg, op.dst);
    if matches!(op.subkind, 3 | 4) && op.src != SC_NO {
        loans::iterator(c, cfg, st, facts, op, emit_it, out);
        return;
    }
    if emit_it && let Some((Expr::Call { callee, .. }, _)) = c.program.arena.exprs.get(op.origin_expr as usize)
        && matches!(c.types.get(c.ty_of(*callee)), Ty::Closure { .. } | Ty::FnPtr { .. }) {
        check_read(cfg, st, op.src, op.span, true, out);
    }
    if emit_it { loans::arguments(c, cfg, st, facts, sum, op, out); }
    let callee = direct_call_id(c, op.origin_expr);
    if emit_it && st.trust == 0 && let Some(m) = reserved::conflict(c, cfg, st, op, callee) {
        // Each call is replayed once. Keep separate reservations on the same line.
        out.push(diag(DIAG_RESERVED_CALL, cfg, m.key, m.span, op.span, m.span));
    } else {
        check_read(cfg, st, op.place, op.span, emit_it, out);
    }
    let cell = callee.and_then(|fid| super::super::summary_ast::cell_write(c, &c.fns[fid as usize]));
    let shared = cell.is_some_and(|(_, elem)| !facts.escape(elem) || super::super::send_ty(c, elem));
    let swap = cell.is_some_and(|(swap, _)| swap);
    let mut cs = body_summary(c, sum, op.origin_expr, cfg.function(c), st.trust != 0);
    capture::specialize(c, cfg, st, sum, op, &mut cs);
    let mut involved = true;
    if emit_it && st.trust == 0 && !(shared && swap) && check_alias(c, cfg, st, facts, sum, (op, cs), &mut involved) {
        let key = if involved && op.place != SC_NO { place_key(cfg, op.place) } else { 0 };
        emit(out, diag(DIAG_ALIAS_MUT, cfg, key, op.span, op.span, op.span));
    }
    if emit_it && st.trust == 0 && super::send::shared_lock_callback_escapes(c, sum, op) {
        emit(out, diag(DIAG_VIEW_MUT, cfg, if op.place != SC_NO { place_key(cfg, op.place) } else { 0 }, op.span, op.span, op.span));
    }
    drop_mut::writes(st, cs.glob_mut);
    let returns_from_lock = super::super::summary::shared_lock_callback_returns_arg(c, sum, op.origin_expr)
        .unwrap_or(cs.ret_b & 1 != 0);
    if emit_it && super::super::summary::shared_lock_scoped_call(c, op.origin_expr)
        && returns_from_lock && expr_ty(c, op.origin_expr).is_some_and(|ty| facts.escape(ty)) {
        emit(out, diag(DIAG_UNLOCKED_BORROW, cfg, dk, op.span, op.span, op.span));
    }
    // Cell writes replace only _val. Shared addresses of the cell stay valid.
    if shared {
        cs.mut_self_fmask = 1;
        if swap { cs.mut_p0_fmask = 1; }
    }
    let vec = callee.map_or(VecOp::Other, |fid| vec_op(c, &c.fns[fid as usize]));
    let owns_return = expr_ty(c, op.origin_expr).is_some_and(|ty| facts.owns(ty));
    let view_return = call_returns_view(c, op);
    let owned_value_return = owns_return && !view_return;
    let recv = receiver(c, op);
    let args = actual_args(c, op.origin_expr);
    let arg_place = |i: usize| cfg.values.get(op.aux as usize + i).copied().unwrap_or(SC_NO);
    if emit_it && st.trust == 0 {
        if callee.is_none() { captured_close::callback(c, cfg, st, facts, op, out); }
        if cs.glob_p & 1 != 0 && op.place != SC_NO && let Some(id) = recv.filter(|id| !namespace_expr(c, *id))
            && !captured_close::nonpublishing_callback(c, facts, sum, op) {
            receiver::global_receiver(c, cfg, st, op, id, out);
        }
        assign::check_slots(c, cfg, st, op, out);
    }
    let view_arg = |arg: super::super::args::ActualArg| is_view_expr(c, arg.expr.0)
        || super::super::args::parameter_ty(c, op.origin_expr, arg.param).is_some_and(|ty| is_view_ty(c, ty));
    // A reset can be a scalar write. Expire the previous allocations before installing a fresh return.
    if cs.reset_p & !1 != 0 {
        for (i, arg) in args.clone().enumerate().take(op.target as usize) {
            if !sum.slot_facts(cs, arg.param.unwrap_or(i) + 1).reset_p { continue; }
            for key in slot_keys(c, cfg, st, arg_place(i), Some(arg.expr)) {
                invalidate_loans(st, key, op.span, true);
            }
        }
    }
    let inc_ar = cs.reset_p & 1 != 0;
    let mut_recv = op.place != SC_NO && (cs.mut_p | cs.close_p) & 1 != 0
        && !(cs.close_p & 1 != 0 && callee.is_some() && captured_close::check(c, cfg, st, op.place, recv, op.span, emit_it, out));
    let moved = (cs.ret_b | cs.ret_a) & 1 != 0 && callee.and_then(|fid| c.fns.get(fid as usize))
        .and_then(|f| super::super::summary::slot_payload(c, f)).is_some();
    let mut receiver_key_cache = None;
    if inc_ar && op.place != SC_NO {
        let keys = receiver_key_cache.get_or_insert_with(|| receiver_keys(c, cfg, st, op));
        for &key in keys.iter() { invalidate_loans(st, key, op.span, true); }
    }
    let writes = vec == VecOp::Clear || mut_recv || cs.scalar_mut & 1 != 0;
    let table = if writes || matches!(vec, VecOp::Item | VecOp::Slice) {
        receiver::vec_receiver(c, cfg, st, op, recv, vec)
    } else { None };
    if writes && let Some(key) = table { invalidate_loans(st, key, op.span, false); }
    if mut_recv && cs.close_p & 1 == 0 && cs.mut_self_fmask & (1 << 63) != 0
        && (inc_ar || !(cs.is_arena || recv.is_some_and(|id| arena_ty(c, c.ty_of(id))))) {
        // Invalidate existing loans before installing the call's fresh result.
        receiver::mutate_incoming_fields(c, cfg, st, op, inc_ar);
    }
    // Receiver writes expire earlier loans. The view returned by this call observes the new state.
    let mut owner = u64::MAX;
    if op.place != SC_NO && (cs.mut_p | cs.scalar_mut) & 1 != 0 && let Some(fid) = callee {
        capture::owned(c, cfg, st, sum, op, fid, out);
        if (cs.close_p | cs.reset_p) & 1 == 0 {
            owner = recv
                .and_then(|id| assign::field_pointer::projected_owner(c, cfg, st, id, None))
                .unwrap_or(u64::MAX);
        }
    }
    if cs.scalar_mut & 1 != 0 && op.place != SC_NO {
        let keys = receiver_key_cache.get_or_insert_with(|| receiver_keys(c, cfg, st, op));
        let active = if callee.is_some() && (cs.close_p | cs.reset_p) & 1 == 0 { recv } else { None };
        loans::scalar_receiver(c, st, op.span, active, keys, cs.scalar_self_fmask, owner);
    }
    let selected = mut_recv && moved && cell.is_none() && !inc_ar && cs.close_p & 1 == 0
        && recv.is_some_and(|id| receiver::mutate_transfer(c, cfg, st, op, id));
    if mut_recv && !selected {
        let is_arena = !inc_ar && cs.close_p & 1 == 0 && (cs.is_arena || recv.is_some_and(|id| arena_ty(c, c.ty_of(id))));
        if !is_arena {
            if let Some(fid) = callee && cs.close_p & 1 == 0
                && cs.mut_self_fmask != 0 && cs.mut_self_fmask & (1 << 63) == 0 {
                let key = recv.map_or(u64::MAX, |id| expr_key(c, cfg, id, 0));
                let except = if key == u64::MAX { place_key(cfg, op.place) } else { key };
                let keys = receiver_key_cache.get_or_insert_with(|| receiver_keys(c, cfg, st, op));
                let inline = keys.len() > 1 && key == keys[0] && cs.reset_p & 1 == 0 && recv.is_some_and(|id|
                    receiver_write::inline_fields(c, cfg, st, facts, id, key, (fid, cs.mut_self_fmask)));
                for &key in if inline { &keys[..1] } else { keys.as_slice() } {
                    receiver_write::mutate_fields(c, st, fid, key, [except, owner], op.span, &cs);
                }
            } else if cs.close_p & 1 == 0 && recv.is_some_and(|id| reach::retained_table(c, cfg, st, op, id, place_key(cfg, op.place), true)) {
                let k = place_key(cfg, op.place);
                st.inval_except(k, k, op.span, inc_ar);
            } else {
                effect(c, cfg, st, facts, op.place, recv.map_or(SC_NO, |id| id.0), op.span, cs.mut_p & 1 != 0,
                    cs.close_p & 1 != 0, inc_ar, false, None, &[], owner, vec, emit_it, out);
            }
        }
    }
    if vec == VecOp::Clear && let Some(key) = table
        && recv.is_some_and(|id| receiver::cleared_vector(c, cfg, st, key, id)) {
        st.clear_deps(key);
        let handle = place_key(cfg, op.place);
        if handle != key {
            swap_retain(&mut st.deps, |d| d.place != handle || d.kind != 3);
        }
    }
    // The callee checks the returned value at its exit. Apply its writes before
    // copying that value. Retained stores have no such ordering guarantee.
    let before_result = !cs.ret_all && sum.slots.returned_write(cs.wide, cs.mut_p, cs.ret_b)
        && (cs.close_p | cs.close_borrow | cs.reset_p | cs.invoke_p) == 0
        && callee.is_some_and(|f| sum.close_paths.get(f as usize).is_some_and(Vec::is_empty))
        && super::super::summary::call_store_edges(c, sum, op.origin_expr).is_empty();
    let inline_write = |st: &mut State, i, pi: usize, expr| {
        let slot = sum.slot_facts(cs, pi + 1);
        if !slot.mut_p || slot.close_p { return false; }
        let paths = sum.call_field_writes(c, op.origin_expr, (pi + 1) as u32);
        if paths.paths().is_empty() || arena_ty(c, c.ty_of(expr))
            || !parameter::precise(c, cfg, st, arg_place(i), expr) { return false; }
        let key = place_key(cfg, arg_place(i));
        if !parameter::mutate_inline(st, key, paths.paths(), op.span, shared && swap, expr_key(c, cfg, expr, 0)) {
            return false;
        }
        st.kill_splits(key);
        true
    };
    let argument_effects = |st: &mut State, out: &mut Vec<Diag>| {
        if (cs.mut_p | cs.scalar_mut | cs.close_p) & !1 == 0 { return; }
        for (i, arg) in args.clone().enumerate().take(op.target as usize) {
            if inline_write(st, i, arg.param.unwrap_or(i), arg.expr) { continue; }
            let pi = arg.param.unwrap_or(i);
            let slot = sum.slot_facts(cs, pi + 1);
            if slot.close_p && callee.is_some() && matches!(c.types.get(c.ty_of(arg.expr)), Ty::Ptr { .. } | Ty::Iface(_))
                && captured_close::check(c, cfg, st, arg_place(i), Some(arg.expr), op.span, emit_it, out) { continue; }
            if slot.close_p || (slot.mut_p && !arena_ty(c, c.ty_of(arg.expr))) {
                let fields = if slot.close_p || callee.is_none() { 0 } else if pi == 0 { cs.mut_p0_fmask } else { parameter::pushed_field(c, op.origin_expr, pi) };
                if fields != 0 && fields & (1 << 63) == 0 && parameter::precise(c, cfg, st, arg_place(i), arg.expr) {
                    parameter::mutated(cfg, st, arg_place(i), fields, op.span, shared && swap, expr_key(c, cfg, arg.expr, 0));
                } else if slot.close_p || !parameter::retained_write(c, cfg, st, arg_place(i), arg.expr, fields, op) {
                    let record = if !sum.read_records.is_empty() && !slot.glob_p && !slot.close_p
                        && op.target == 1 {
                        effect::input_record(c, sum, op, arg.expr)
                    } else { None };
                    let saved = if let Some(fid) = callee && pi == 0 && !cs.has_defer
                        && !cs.has_cleanup_or_dispatch
                        && matches!(super::super::summary::resolved_call(c, op.origin_expr), Some(ExprRes::Fn(_)))
                        && (cs.close_p | cs.close_borrow | cs.invoke_p | cs.reset_p | cs.glob_mut | cs.glob_p) == 0
                        && sum.close_paths.get(fid as usize).is_some_and(Vec::is_empty) {
                        effect::incoming_copies(c, cfg, st, facts, sum, fid, arg.expr)
                    } else { Vec::new() };
                    effect(c, cfg, st, facts, arg_place(i), arg.expr.0, op.span, slot.mut_p, slot.close_p,
                        false, before_result, record, &saved, u64::MAX, VecOp::Other, emit_it, out);
                }
            }
            if slot.mut_p || slot.scalar_mut || slot.close_p { st.kill_splits(place_key(cfg, arg_place(i))); }
        }
    };
    if before_result { argument_effects(st, out); }
    if dk != u64::MAX {
        st.clear_moved_closed(dk);
        st.clear_deps(dk);
        let record = (view_return || owns_return) && parameter::returned_record(c, cfg, st, facts, op, &cs, dk)
            || before_result && view_return && !owns_return && effect::returned_pointer(c, cfg, st, sum, op, &cs, dk);
        let field_address = view_return && !owns_return && !record
            && field_address::returned(c, cfg, st, op, sum, &cs, callee);
        let mut element = false;
        let mut payload = None;
        if (view_return || owns_return) && !record && !field_address {
            if op.place != SC_NO && !recv.is_some_and(|id| namespace_expr(c, id)) && (cs.ret_b & 1 != 0 || cs.ret_a & 1 != 0) {
                let allow_temp = recv.is_some_and(|id| facts.owns(c.ty_of(id)));
                let kind = if (cs.ret_a & 1 != 0 || cs.is_arena) && cs.ret_b & 1 == 0 { 3 } else { 0 };
                // A plain record can forward an external pointer without lending its own slot.
                let ty = recv.map(|id| c.ty_of(id));
                let interface = ty.is_some_and(|t| matches!(c.types.get(t), Ty::Iface(_)));
                let owned = allow_temp
                    || ty.is_some_and(|t| matches!(c.types.get(t), Ty::Ptr { inner, .. } if facts.owns(*inner)));
                let pointer = ty.is_some_and(|t| matches!(c.types.get(t), Ty::Ptr { .. }));
                if owns_return && !moved
                    && (cs.ret_self_anchor != 0 || view_return && (owned || interface || kind == 3))
                {
                    receiver::owning_receiver(c, cfg, st, op, cs, recv, dk, kind, interface);
                }
                let external_view = expr_ty(c, op.origin_expr).is_some_and(|ty| matches!(c.types.get(ty), Ty::Str | Ty::Bytes | Ty::Slice { .. }));
                if table.is_none() && !owns_return && matches!(vec, VecOp::Item | VecOp::Slice) {
                    receiver::joined_table(c, cfg, st, op, dk, vec, recv);
                }
                let transferred = moved && receiver::slot_payload_backing(c, cfg, st, op, kind, pointer, owns_return);
                let forwarded = owns_return && !moved && !owned && pointer && cs.ret_self_anchor == 0
                    && kind != 3 && receiver::returned(c, cfg, st, facts, sum, cs, op);
                if transferred || forwarded { }
                else if let Some(key) = table && vec == VecOp::Slice {
                    projection::borrow_table(st, dk, key, op.span);
                } else if let Some(key) = table && !owns_return && vec == VecOp::Item {
                    projection::copy_elements(st, dk, key, false);
                } else if !owns_return && kind == 0 && element_address::returned(c, cfg, st, op, callee, recv, dk) {
                    element = true;
                } else if !owns_return && kind != 3 && receiver::returned(c, cfg, st, facts, sum, cs, op) { }
                else if owned_value_return || (owns_return && allow_temp)
                    || (external_view && recv.is_some_and(|id| non_owning_record(c, facts, id))) { copy_backing(cfg, st, dk, op.place, kind); }
                else {
                    prop_slot(cfg, st, dk, op.place, op.span, kind, allow_temp, false);
                    // The receiver can own a guard or allocation while also carrying unrelated loans.
                    let owner = place_key(cfg, op.place);
                    if allow_temp && !owns_return && kind == 0 && !st.deps.iter().any(|d| d.place == dk && d.target == owner && d.lifetime()) {
                        let _ = add_dep(st, Dep { place: dk, target: owner, origin: op.span, kind: 3, ..Dep::default() });
                    }
                }
                let owner = place_key(cfg, op.place);
                if external_view && !owns_return && cs.ret_b == 1 && let Some(id) = recv {
                    if field_tag(owner) != 0 && !pointer && c.vec_buf_elem(c.ty_of(id)).is_some_and(|(_, _, elem)|
                        expr_ty(c, op.origin_expr).and_then(|v| c.types.elem_ty(v)) == Some(elem)) {
                        payload = Some(owner);
                    }
                    field_address::indexed_view(c, cfg, st, id, dk);
                }
                // A return can borrow inline receiver storage even when it also owns a value.
                if callee.is_some() && cs.ret_b & 1 != 0 && cs.ret_self_anchor != 0 && root_kind(owner) == SC_ROOT_TEMP
                    && recv.is_some_and(|id| materialized_receiver(c, id)) {
                    let _ = add_dep(st, Dep { place: dk, target: owner, origin: op.span, address: true, ..Dep::default() });
                }
            }
            for (i, arg) in args.clone().enumerate().take(op.target as usize) {
                let pi = arg.param.unwrap_or(i);
                let slot = sum.slot_facts(cs, pi + 1);
                if view_return && !owns_return && slot.ret_b && let Some(ret) = expr_ty(c, op.origin_expr) {
                    let key = place_key(cfg, arg_place(i));
                    if reach::vector_payload(c, c.ty_of(arg.expr), ret, true) {
                        receiver::addressed_tables(st, key, dk, None);
                    } else {
                        let fields = if pi == 0 && callee.is_some() { cs.ret_p0_fmask } else { 0 };
                        reach::record_backing(c, st, c.ty_of(arg.expr), key, dk, fields);
                    }
                }
                if (slot.ret_b || slot.ret_a)
                    && (facts.owns(c.ty_of(arg.expr)) || view_arg(arg) || c.ty_of(arg.expr) == c.types.u64_) {
                    // An integer address may carry a real loan but never owns storage itself.
                    if c.ty_of(arg.expr) == c.types.u64_ {
                        copy_backing(cfg, st, dk, arg_place(i), 0);
                        continue;
                    }
                    if emit_it && st.trust == 0 && !owns_return && view_arg(arg) {
                        diagnostic_sites::check_forwarded_view(c, cfg, st, op, arg_place(i), out);
                    }
                    let kind = if slot.ret_a && !slot.ret_b { 3 } else { 0 };
                    // Keep the aggregate loan as well as the field selected by a pattern.
                    if let Some(ExprRes::EnumConstruct(en, tag) | ExprRes::EnumVal(en, tag)) = super::super::summary::resolved_call(c, op.origin_expr)
                        && matches!(c.types.get(c.ty_of(arg.expr)), Ty::Ptr { .. }) {
                        let field = super::super::summary_ast::payload_slot(&c.types.enums[en.0 as usize], *tag as usize, pi);
                        prop_slot(cfg, st, compose_field(dk, field.into()), arg_place(i), op.span, kind, false, true);
                    }
                    if vec == VecOp::From && pi == 0 {
                        projection::copy_elements(st, dk, place_key(cfg, arg_place(i)), true);
                    } else if pi == 0 && cs.ret_p0_fmask != 0 && cs.ret_p0_fmask & (1 << 63) == 0
                        && direct_call_id(c, op.origin_expr).is_some()
                        && parameter::precise(c, cfg, st, arg_place(i), arg.expr) {
                        parameter::returned(cfg, st, dk, arg_place(i), cs.ret_p0_fmask, kind, op.span);
                    } else if owned_value_return || (owns_return && facts.owns(c.ty_of(arg.expr))) { copy_backing(cfg, st, dk, arg_place(i), kind); }
                    else if !super::copy::copied_slot(c, cfg, st, op.origin_expr, arg_place(i), arg.expr) {
                        prop_slot(cfg, st, dk, arg_place(i), op.span, kind, facts.owns(c.ty_of(arg.expr)), false);
                        if kind == 0 && let Some(key) = assign::view_slot(c, st, place_key(cfg, arg_place(i)), arg.expr) {
                            projection::copy_elements(st, dk, key, false);
                        }
                    }
                }
            }
        }
        // An input identifies a possible owner. Only a resolved result identifies its exact address.
        if !record && !field_address && !element {
            for d in &mut st.deps {
                if d.place == dk {
                    d.address = false;
                    d.payload |= payload == Some(d.target);
                }
            }
        }
    }
    if emit_it && mut_recv && recv.is_some_and(|id| facts.owns(c.ty_of(id))) {
        for (i, arg) in args.clone().enumerate().take(op.target as usize) {
            if view_arg(arg) && !recv.is_some_and(|id| byte_buffer_method(c, id)) {
                // Retained elements can share a source without pointing into the vector's storage.
                let elements = vec_storage::local_vector_storage(c, cfg, st, op, recv);
                assign::check_owner(c, st, cfg, place_key(cfg, op.place), place_key(cfg, arg_place(i)), elements, op.span, out);
            }
        }
    }
    if emit_it && st.trust == 0 && (cs.glob_p != 0 || cs.glob_all) {
        let first = out.len();
        for (i, arg) in args.clone().enumerate().take(op.target as usize) {
            if !view_arg(arg) && !facts.owns(c.ty_of(arg.expr)) { continue; }
            if !sum.slot_facts(cs, arg.param.unwrap_or(i) + 1).glob_p { continue; }
            let ak = place_key(cfg, arg_place(i));
            if root_kind(ak) == SC_ROOT_TEMP && (matches!(c.program.arena.get_expr(arg.expr).0, Expr::FStr(_)) || facts.owns(c.ty_of(arg.expr))) {
                if loans::consumed(c, facts, st, op.origin_expr, arg, ak) { continue; }
                loans::escape(c, cfg, st, op, Some(arg.expr), (ak, op.span), out);
            } else if let Some(d) = st.deps.iter().find(|d| d.place == ak && d.lifetime() && local_temp(d.target)) {
                emit(out, diag(DIAG_ESCAPE, cfg, d.target, op.span, d.origin, op.span));
            }
        }
        for d in &mut out[first..] { d.global_arg = d.kind == DIAG_ESCAPE; }
    }
    close_effects::apply(c, cfg, st, sum, op, emit_it, out);
    if !before_result { argument_effects(st, out); }
    if op.place != SC_NO {
        let edges = call_intra_edges(c, sum, op.origin_expr);
        if !edges.is_empty() {
            let keys = receiver_key_cache.get_or_insert_with(|| receiver_keys(c, cfg, st, op));
            for &key in keys.iter() {
                for edge in edges {
                    let dst = compose_field(key, edge.dst_fidx as u64);
                    let target = if edge.src_path == 0 { compose_field(key, edge.src_fidx as u64) }
                        else { super::super::summary::field_writes::project_write(key, edge.src_path) };
                    let _ = add_dep(st, Dep { place: dst, target, origin: op.span, kind: edge.kind, ..Dep::default() });
                }
            }
        }
    }
    if swap && op.place != SC_NO && op.target > 0 && (op.aux as usize) < cfg.values.len() {
        if !shared { swap_deps(cfg, st, op, emit_it, out); }
    } else {
        for &edge in super::super::summary::call_store_edges(c, sum, op.origin_expr) {
            store_edge(c, cfg, st, facts, sum, edge, op, emit_it, out);
        }
    }
    capture::invoke(c, cfg, st, sum, returned, op, cs, emit_it, out);
}

#[cfg(test)]
mod tests;
