use super::*;

// A plain function pointer stored in a field has no receiver or hidden environment.
pub(in crate::check::scfg) fn fn_field(c: &Checked, callee: crate::ast::ExprId) -> bool {
    matches!(c.expr_res.get(&callee), Some(ExprRes::FieldAccess(..)))
        && matches!(c.types.get(c.ty_of(callee)), Ty::FnPtr { .. })
}

pub(crate) fn resolved_call(c: &Checked, eid: u32) -> Option<&ExprRes> {
    if eid == SC_NO {
        return None;
    }
    let Expr::Call { callee, .. } = c.program.arena.get_expr(crate::ast::ExprId(eid)).0 else { return None };
    c.expr_res.get(callee).or_else(|| c.expr_res.get(&crate::ast::ExprId(eid)))
}

fn call_target(c: &Checked, eid: u32) -> Option<(u32, Option<usize>, Option<usize>)> {
    match resolved_call(c, eid) {
        Some(ExprRes::Fn(fid) | ExprRes::FnVal(fid)) => Some((fid.0, None, None)),
        Some(ExprRes::MethodCall { func, .. }) => Some((func.0, None, None)),
        Some(ExprRes::PushFStr { push_fn, .. }) => Some((push_fn.0, None, None)),
        Some(ExprRes::IfaceCall { iface, method, .. }) => Some((u32::MAX, Some(iface.0 as usize), Some(*method))),
        Some(ExprRes::Local(_) | ExprRes::FieldAccess(..)) => {
            let Expr::Call { callee, args, .. } = c.program.arena.get_expr(crate::ast::ExprId(eid)).0 else {
                return None;
            };
            c.known_fn(*callee, args.len()).map(|fid| (fid.0, None, None))
        }
        _ => None,
    }
}

pub(crate) fn direct_call_id(c: &Checked, eid: u32) -> Option<u32> {
    call_target(c, eid).and_then(|(fid, _, _)| (fid != u32::MAX).then_some(fid))
}

// A recursive field can have the same pointer type as its parent.
pub(in crate::check::scfg) fn identity_arg(c: &Checked, eid: u32) -> bool {
    use crate::ast::Stmt;
    let Some(fid) = direct_call_id(c, eid) else { return false };
    let f = &c.fns[fid as usize];
    let [(name, ty, _)] = f.params.as_slice() else { return false };
    if f.ret != *ty || f.recv.is_some() || f.recv_enum.is_some() || f.fallible { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    let [stmt] = body.as_slice() else { return false };
    let arena = &c.program.arena;
    let (Stmt::Expr(e) | Stmt::Return(Some(e))) = arena.get_stmt(*stmt).0 else { return false };
    id.0 == fid && reqs.is_empty() && ens.is_empty() && matches!(arena.get_expr(*e).0, Expr::Ident(_))
        && matches!(c.expr_res.get(e), Some(ExprRes::Local(n)) if n == name)
}

pub(in crate::check::scfg) fn is_close(f: &crate::check::FnSig) -> bool {
    f.name.split('$').next() == Some("close") && f.params.is_empty() && (f.recv.is_some() || f.recv_enum.is_some())
}

pub(in crate::check::scfg) fn closes_value(c: &Checked, eid: u32) -> bool {
    let resolved = c.expr_res.get(&crate::ast::ExprId(eid)).or_else(|| resolved_call(c, eid));
    match resolved {
        Some(ExprRes::Builtin(Builtin::DropVal(close))) => close.is_some(),
        Some(ExprRes::IfaceCall { iface, method, .. }) => c
            .types
            .ifaces
            .get(iface.0 as usize)
            .and_then(|i| i.methods.get(*method))
            .is_some_and(|m| m.name == "close" && m.params.is_empty()),
        _ => direct_call_id(c, eid).and_then(|f| c.fns.get(f as usize)).is_some_and(is_close),
    }
}

impl Summary {
    // Nested calls can append edges while walking this range. Only the indexed prefix is sorted.
    pub(in crate::check::scfg) fn store_range(&self, fid: u32) -> std::ops::Range<usize> {
        let edges = &self.stores[..self.indexed_stores];
        edges.partition_point(|e| e.fid < fid)..edges.partition_point(|e| e.fid <= fid)
    }
}

pub(crate) fn call_store_edges<'a>(c: &Checked, sum: &'a Summary, eid: u32) -> &'a [StoreEdge] {
    let Some((fid, iid, mid)) = call_target(c, eid) else {
        if eid == SC_NO {
            return &[];
        }
        let Expr::Call { callee, .. } = c.program.arena.get_expr(crate::ast::ExprId(eid)).0 else { return &[] };
        if c.expr_ty.get(callee).is_some_and(|t| matches!(c.types.get(*t), Ty::FnPtr { .. } | Ty::Closure { .. })) {
            return sum.fnptr_stores.get(c.ty_of(*callee).0 as usize).map_or(&[], Vec::as_slice);
        }
        return &[];
    };
    let direct = if fid == u32::MAX { boxed_iface_target(c, eid).map(|f| f.0) } else { Some(fid) };
    if let Some(fid) = direct { return &sum.stores[sum.store_range(fid)]; }
    iid.zip(mid).and_then(|(i, m)| sum.iface_stores.get(i)?.get(m)).map_or(&[], Vec::as_slice)
}

pub(crate) fn call_intra_edges<'a>(c: &Checked, sum: &'a Summary, eid: u32) -> &'a [IntraEdge] {
    let Some(fid) = direct_call_id(c, eid).or_else(|| boxed_iface_target(c, eid).map(|f| f.0)) else { return &[] };
    let start = sum.intra_edges.partition_point(|e| e.fid < fid);
    let end = sum.intra_edges.partition_point(|e| e.fid <= fid);
    &sum.intra_edges[start..end]
}

pub(in crate::check::scfg) fn call_summary_in(
    c: &Checked,
    sum: &Summary,
    eid: u32,
    caller: Option<&crate::check::FnSig>,
) -> FnSummary {
    let Some((fid, iface, method)) = call_target(c, eid) else {
        if eid == SC_NO {
            return FnSummary::default();
        }
        let Expr::Call { callee, args, .. } = c.program.arena.get_expr(crate::ast::ExprId(eid)).0 else {
            return FnSummary::default();
        };
        return match resolved_call(c, eid) {
            Some(ExprRes::Builtin(Builtin::DropVal(Some(fid)))) => {
                sum.fns.get(fid.0 as usize).copied().unwrap_or_default()
            }
            Some(ExprRes::Builtin(b)) if b.output_mask() != 0 => {
                FnSummary { mut_p: b.output_mask() << 1, ..FnSummary::default() }
            }
            // A view-free copy and an owned SDK slot load produce independent values.
            Some(ExprRes::Builtin(b)) if b.is_load() && slot_load::independent(c, caller, eid, args) => {
                FnSummary::default()
            }
            Some(ExprRes::Builtin(b)) if b.is_load() || matches!(b, Builtin::Cast(_)) => {
                FnSummary { ret_b: 2, ..FnSummary::default() }
            }
            Some(ExprRes::EnumVal(..) | ExprRes::EnumConstruct(..)) => {
                FnSummary { ret_b: u64::MAX, ..FnSummary::default() }
            }
            Some(ExprRes::ExternFn(xid)) => sum.externs.get(xid.0 as usize).copied().unwrap_or_else(top),
            _ if c
                .expr_ty
                .get(callee)
                .is_some_and(|t| matches!(c.types.get(*t), Ty::FnPtr { .. } | Ty::Closure { .. })) =>
            {
                sum.fnptr.get(c.ty_of(*callee).0 as usize).copied().unwrap_or_else(top)
            }
            _ => FnSummary::default(),
        };
    };
    if fid != u32::MAX {
        let mut cs = sum.fns.get(fid as usize).copied().unwrap_or_default();
        if cs.glob_p != 0 && cs.invoke_p != 0 && !cs.glob_all && cs.wide == 0 && literal_reader(c, eid, FnId(fid)) {
            cs.glob_p = 0;
        }
        return cs;
    }
    let (Some(iid), Some(mid)) = (iface, method) else { return FnSummary::default() };
    if let Some(fid) = boxed_iface_target(c, eid) {
        return sum.fns.get(fid.0 as usize).copied().unwrap_or_else(top);
    }
    sum.iface.get(iid).and_then(|row| row.get(mid)).copied().unwrap_or_else(top)
}
