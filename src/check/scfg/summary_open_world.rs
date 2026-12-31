//! Open-world interface dispatch and conservative summary budget fallback.
use super::*;
use crate::check::safety_util;
use crate::ast::{ExprId, StmtId};

pub(super) fn top() -> FnSummary {
    FnSummary { ret_b: u64::MAX, mut_p: u64::MAX, invoke_p: u64::MAX, glob_p: u64::MAX, glob_mut: u64::MAX, ..FnSummary::default() }
}

pub(super) fn is_arena_receiver(c: &Checked, sig: &crate::check::FnSig) -> bool {
    if sig.has_arena_trust { return true; }
    let Some(sid) = sig.recv else { return false };
    let Some(s) = c.types.structs.get(sid.0 as usize) else { return false };
    if s.name == "Pool" && c.program.modules.get(s.module).is_some_and(|m| m.name == "pool") { return true; }
    s.name == "Arena" && safety_util::std_short_name(&c.program.modules, s.module) == Some("mem")
}

pub(super) fn boxed_iface_target(c: &Checked, eid: u32) -> Option<FnId> {
    let ExprRes::IfaceCall { recv, iface, method } = c.expr_res.get(&crate::ast::ExprId(eid))
        .or_else(|| resolved_call(c, eid))? else { return None };
    let mut receiver = *recv;
    for _ in 0..4 {
        if let Some(&vt) = c.expr_iface_box.get(&receiver) {
            let (boxed_iface, _, fids) = c.vtables.get(vt as usize)?;
            if *boxed_iface == *iface { return fids.get(*method).copied(); }
            return None;
        }
        match c.program.arena.get_expr(receiver).0 {
            Expr::Cast { inner, .. } => receiver = *inner,
            _ => return None,
        }
    }
    None
}

fn widened_top() -> FnSummary {
    FnSummary {
        ret_b: u64::MAX, ret_a: u64::MAX, mut_p: u64::MAX, scalar_mut: u64::MAX,
        close_borrow: u64::MAX, close_p: u64::MAX, reset_p: u64::MAX, invoke_p: u64::MAX, glob_p: u64::MAX, glob_mut: u64::MAX,
        mut_self_fmask: u64::MAX, mut_p0_fmask: u64::MAX, ret_p0_fmask: u64::MAX,
        scalar_self_fmask: u64::MAX, ret_self_fmask: u64::MAX, ret_self_anchor: u64::MAX,
        ret_all: true, glob_all: true, ..FnSummary::default()
    }
}

pub(super) fn widen_summaries(sum: &mut Summary) {
    sum.fns.fill(widened_top());
    for row in &mut sum.iface { row.fill(widened_top()); }
    sum.fnptr.fill(widened_top());
    sum.stores.clear(); sum.indexed_stores = 0;
    sum.intra_edges.clear();
    for row in &mut sum.iface_stores { row.clear(); }
    for row in &mut sum.fnptr_stores { row.clear(); }
    for row in &mut sum.invoke_args { row.clear(); }
    sum.return_closures.clear();
}

pub(super) fn is_const_read_only_param(c: &Checked, ty: TyId) -> bool {
    let (Ty::Ptr { is_const: true, inner } | Ty::Slice { is_const: true, inner }) = *c.types.get(ty) else { return false };
    let external_mut = |t| crate::check::safety_arena::has_ext_mut_ptr(&c.types, &c.program.modules, t, &mut Vec::new());
    // Keep embedded Cells and external mutable handles conservative.
    !external_mut(ty) && !external_mut(inner)
}

pub(super) fn clear_const_mut_params(c: &Checked, params: &[TyId], out: &mut FnSummary) {
    for (i, &ty) in params.iter().take(62).enumerate() {
        if is_const_read_only_param(c, ty) { out.mut_p &= !(1 << (i + 1)); }
    }
    if params.len() >= 63 && params[62..].iter().all(|&ty| is_const_read_only_param(c, ty)) {
        out.mut_p &= !(1 << 63);
    }
}

pub(super) fn unknown_fnptr_summary(c: &Checked, params: &[TyId]) -> FnSummary {
    let overflow = params.len() >= 63;
    let mut out = FnSummary { glob_mut: 0, ret_all: overflow, glob_all: overflow, ..top() };
    clear_const_mut_params(c, params, &mut out);
    out
}

pub(super) fn unknown_iface_summary(c: &Checked, iid: usize, mid: usize) -> FnSummary {
    let method = c.types.ifaces.get(iid).and_then(|i| i.methods.get(mid));
    let effect = method.map_or(Effects::STATE.0, |m| m.effects.0);
    let gp = if effect & (Effects::MEM.0 | Effects::STATE.0) != 0 { u64::MAX } else { 0 };
    let params: Vec<TyId> = method.map_or_else(Vec::new, |m| m.params.iter().map(|p| p.1).collect());
    let ret_b = method.is_none_or(|m| safety_util::is_escape_ty(&c.types, m.ret, &mut Vec::new()));
    let overflow = params.len() >= 63;
    let mut out = FnSummary {
        ret_b: if ret_b { u64::MAX } else { 0 }, mut_p: u64::MAX, invoke_p: u64::MAX, glob_p: gp, glob_mut: gp,
        ret_all: overflow, glob_all: overflow && gp != 0, ..FnSummary::default()
    };
    clear_const_mut_params(c, &params, &mut out);
    out
}

pub(super) fn unknown_extern_summary(c: &Checked, xid: crate::types::ExternId) -> FnSummary {
    let Some(ex) = c.externs.get(xid.0 as usize) else { return top() };
    let mut out = FnSummary { glob_mut: u64::MAX, ..FnSummary::default() };
    let ret_view = safety_util::is_escape_ty(&c.types, ex.ret, &mut Vec::new());
    for (i, &(_, ty)) in ex.params.iter().enumerate() {
        let bit = crate::check::scfg::ir::slot_bit(i + 1);
        let flags = extern_flags(c, ty, ret_view);
        if matches!(c.types.get(ty), Ty::FnPtr { .. } | Ty::Closure { .. }) {
            out.invoke_p |= bit;
        }
        if flags & MUTATE != 0 { out.mut_p |= bit; }
        if flags & BORROW != 0 { out.ret_b |= bit; }
        if flags & GLOBAL != 0 { out.glob_p |= bit; }
    }
    out
}

// Send values can own buffers, but cannot contain a borrowed view of the argument.
fn independent_value(c: &Checked, ty: TyId) -> bool {
    ty != c.types.error && ty != crate::check::fx::NO_TY
        && (scalar(c, ty) || safety_util::is_send_ty(&c.types, &c.program.modules, ty, &mut Vec::new()))
}

// Literal environments and leading table arguments are separate from the record inputs.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Reader { Literal, Helper, Table }

type Inputs = (FnId, Reader);

fn input_field(c: &Checked, (fid, kind): Inputs, id: ExprId, base: ExprId, name: &str) -> bool {
    let Some(ExprRes::FieldAccess(sid, i)) = c.expr_res.get(&id) else { return false };
    let Some(ExprRes::Local(local)) = c.expr_res.get(&base) else { return false };
    let f = &c.fns[fid.0 as usize];
    let ty = c.ty_of(base);
    let inner = match *c.types.get(ty) {
        Ty::Ptr { is_const: true, inner } => inner,
        Ty::Struct(_) if kind != Reader::Literal => ty,
        _ => return false,
    };
    matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
        && f.params.iter().skip(usize::from(kind != Reader::Helper)).any(|p| &p.0 == local && p.1 == ty)
        && matches!(c.types.get(inner), Ty::Struct(s) if s == sid)
        && c.types.structs[sid.0 as usize].fields.get(*i).is_some_and(|x| x.name == name && x.ty == c.ty_of(id))
}

// A scalar result alone does not rule out an encoded address. Inspect only
// value expressions in the checked body, before call summaries have converged.
fn text_operand(c: &Checked, id: ExprId, depth: u8, inputs: Option<Inputs>) -> bool {
    let ty = c.ty_of(id);
    if depth == 0 || ty != c.types.str_ && !scalar(c, ty) { return false; }
    let read = |e| text_operand(c, e, depth - 1, inputs);
    match c.program.arena.get_expr(id).0 {
        Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
        Expr::Int(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) => true,
        Expr::Field { base, name } => name == "len" && c.ty_of(*base) == c.types.str_ && read(*base)
            || inputs.is_some_and(|params| input_field(c, params, id, *base, name)),
        Expr::Index { base, idx, .. } => c.ty_of(*base) == c.types.str_ && read(*base) && read(*idx),
        Expr::Binary { lhs, rhs, .. } => read(*lhs) && read(*rhs),
        Expr::Unary { inner, .. } | Expr::Cast { inner, .. } => scalar(c, c.ty_of(*inner)) && read(*inner),
        _ => false,
    }
}

fn text_reader(c: &Checked, fid: FnId) -> bool {
    let f = &c.fns[fid.0 as usize];
    if f.recv.is_some() || f.recv_enum.is_some() || f.fallible || !scalar(c, f.ret)
        || f.effective_effects().0 != 0 || !f.params.iter().any(|p| p.1 == c.types.str_)
        || f.params.iter().any(|p| p.1 != c.types.str_ && !scalar(c, p.1)) { return false; }
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    if *id != fid || !reqs.is_empty() || !ensures.is_empty() { return false; }
    // The standard sort comparator reads the same bytes as str.cmp with word loads.
    if f.name == "cmp_str" && safety_util::std_short_name(&c.program.modules, f.module) == Some("_sort_core") {
        return f.params.len() == 2 && f.params.iter().all(|p| p.1 == c.types.str_) && f.ret == c.types.i64_;
    }
    if f.has_trust || f.has_arena_trust || body.len() != 1 { return false; }
    let crate::ast::Stmt::Expr(e) = *c.program.arena.get_stmt(body[0]).0 else { return false };
    text_operand(c, e, 24, None)
}

fn scalar(c: &Checked, ty: TyId) -> bool {
    matches!(c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
}

// A callback type can permit effects that this literal never uses. Specialize
// only a direct wrapper with no other statements, captures or implicit calls.
fn reader_stmts(c: &Checked, fid: FnId) -> Option<&[StmtId]> {
    let f = c.fns.get(fid.0 as usize)?;
    if f.recv.is_some() || f.recv_enum.is_some() || f.has_trust || f.has_arena_trust
        || f.fallible || !f.errs.is_empty() || !scalar(c, f.ret) { return None; }
    let (key, _, reqs, ensures, body) = c.fn_bodies.get(fid.0 as usize)?;
    (*key == fid && reqs.is_empty() && ensures.is_empty() && !body.is_empty()).then_some(body)
}

fn reader_body(c: &Checked, body: &[StmtId]) -> Option<ExprId> {
    use crate::ast::Stmt;
    let [stmt] = body else { return None };
    let (Stmt::Expr(e) | Stmt::Return(Some(e))) = *c.program.arena.get_stmt(*stmt).0 else { return None };
    Some(e)
}

pub(super) fn literal_reader(c: &Checked, eid: u32, fid: FnId) -> bool {
    let f = &c.fns[fid.0 as usize];
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(ExprId(eid)).0 else { return false };
    if !matches!(c.expr_res.get(callee), Some(ExprRes::Fn(id)) if *id == fid)
        || args.len() != f.params.len() || args.len() >= 63 { return false; }
    let Some(call) = reader_stmts(c, fid).and_then(|b| reader_body(c, b)) else { return false };
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(call).0 else { return false };
    let Some(ExprRes::Local(name)) = c.expr_res.get(callee) else { return false };
    let Some(slot) = f.param_index(name) else { return false };
    let ty = f.params[slot].1;
    let Ty::Closure { params, .. } = c.types.get(ty) else { return false };
    if !matches!(c.program.arena.get_expr(*callee).0, Expr::Ident(_)) || c.ty_of(*callee) != ty
        || args.len() != params.len() { return false; }
    let ptr = |t| matches!(c.types.get(t), Ty::Ptr { inner, .. } if *inner == c.types.str_);
    for (i, &(_, t, _)) in f.params.iter().enumerate() {
        if i != slot && t != c.types.str_ && !scalar(c, t) && !ptr(t) { return false; }
    }
    for arg in args {
        if text_operand(c, arg.value, 24, None) { continue; }
        let Expr::Deref(p) = *c.program.arena.get_expr(arg.value).0 else { return false };
        if !ptr(c.ty_of(p)) || !matches!(c.expr_res.get(&p), Some(ExprRes::Local(_))) { return false; }
    }
    let Some(a) = super::super::args::actual_args(c, eid).find(|a| a.param == Some(slot)) else { return false };
    if !matches!(c.program.arena.get_expr(a.expr).0, Expr::Lambda { .. }) { return false; }
    let Some(ExprRes::Closure { thunk, captures }) = c.expr_res.get(&a.expr) else { return false };
    captures.is_empty() && params.iter().all(|&t| t == c.types.str_ || scalar(c, t))
        && reader_stmts(c, *thunk).and_then(|b| reader_body(c, b)).is_some_and(|e| text_operand(c, e, 24, None))
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum CallbackInputs { Blocked, Plain, Text, Fields }

pub(super) fn callback_inputs(c: &Checked, t: &Ty, scalar_globals: bool) -> CallbackInputs {
    use CallbackInputs::*;
    let Ty::Closure { params, ret, effects, errors } = t else { return Blocked };
    if effects.0 & (Effects::MEM.0 | Effects::STATE.0) != 0 || !c.externs.is_empty() { return Blocked; }
    if !scalar_globals && !c.globals.iter().all(|g| independent_value(c, g.ty)) { return Blocked; }
    let mut inputs = Plain;
    let mut records = true;
    for &ty in params {
        if ty == c.types.str_ || scalar(c, ty) { continue; }
        if !is_const_read_only_param(c, ty) { return Blocked; }
        let (Ty::Ptr { inner, .. } | Ty::Slice { inner, .. }) = *c.types.get(ty) else { return Blocked };
        records &= matches!(c.types.get(ty), Ty::Ptr { .. }) && matches!(c.types.get(inner), Ty::Struct(_));
        if independent_value(c, inner) { continue; }
        if errors.is_some() { return Blocked; }
        let text_pointer = inner == c.types.str_ && matches!(c.types.get(ty), Ty::Ptr { .. });
        if !text_pointer && !readonly_text_record(c, inner) { inputs = Fields; }
        else if inputs == Plain { inputs = Text; }
    }
    if inputs == Fields && (!records || effects.0 != 0 || !scalar(c, *ret)) { return Blocked; }
    inputs
}

// A const record can expose borrowed text without exposing writable storage.
fn readonly_text_record(c: &Checked, ty: TyId) -> bool {
    let Ty::Struct(sid) = *c.types.get(ty) else { return false };
    let fields = &c.types.structs[sid.0 as usize].fields;
    fields.iter().any(|f| f.ty == c.types.str_)
        && fields.iter().all(|f| f.ty == c.types.str_ || scalar(c, f.ty))
}

fn reader_call(c: &Checked, callee: ExprId) -> Option<&crate::check::FnSig> {
    let Some(ExprRes::Fn(fid)) = c.expr_res.get(&callee) else { return None };
    let f = &c.fns[fid.0 as usize];
    let cmp = f.name == "cmp" && safety_util::std_short_name(&c.program.modules, f.module) == Some("str");
    (f.recv.is_none() && (cmp || text_reader(c, *fid))).then_some(f)
}

pub(super) fn projection_reader(c: &Checked, fid: FnId) -> bool {
    let Some(e) = reader_stmts(c, fid).and_then(|b| reader_body(c, b)) else { return false };
    if c.fns[fid.0 as usize].effective_effects().0 != 0 { return false; }
    let read = |id| text_operand(c, id, 24, Some((fid, Reader::Literal)));
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(e).0 else { return read(e) };
    reader_call(c, *callee).is_some_and(|f| f.params.len() == args.len()) && args.iter().all(|a| read(a.value))
}

// Solve each record callback once after stores and method effects have converged.
// An absent target gives no evidence that the incoming view stays local.
pub(super) fn collect_read_records(c: &Checked, sum: &mut Summary, thunks: &[(FnId, bool)]) {
    if thunks.is_empty() { return; }
    for (i, ty) in c.types.tys.iter().enumerate() {
        let Ty::Closure { params, ret, effects, .. } = ty else { continue };
        let [arg] = &params[..] else { continue };
        if *ret != c.types.void || effects.0 & (Effects::MEM.0 | Effects::STATE.0) != 0
            || sum.fnptr[i].glob_p != 0 { continue; }
        let Ty::Ptr { inner, is_const: true } = *c.types.get(*arg) else { continue };
        if !matches!(c.types.get(inner), Ty::Struct(_)) { continue; }
        let mut found = false;
        for &(fid, _) in thunks {
            let j = fid.0 as usize;
            let f = &c.fns[j];
            if f.fallible || !f.errs.is_empty() || f.recv.is_some() || f.recv_enum.is_some()
                || f.params.len() != 2 || f.params[1].1 != *arg || f.ret != *ret { continue; }
            let x = sum.fns[j];
            let start = sum.stores.partition_point(|e| e.fid < fid.0);
            if x.has_defer || x.glob_p != 0 || !sum.invoke_args[j].is_empty()
                || sum.stores.get(start).is_some_and(|e| e.fid == fid.0)
                || f.effective_effects().0 & (Effects::MEM.0 | Effects::STATE.0) != 0
                || capture_retains(c, fid, Some(sum)) {
                found = false;
                break;
            }
            found = true;
        }
        if found { sum.read_records.push(TyId(i as u32)); }
    }
}

// Receiver methods may read the record. Check their growing summaries too.
fn read_method(c: &Checked, sum: &Summary, fid: FnId, base: ExprId) -> bool {
    let Ty::Ptr { inner, is_const: true } = *c.types.get(c.ty_of(base)) else { return false };
    let Ty::Struct(sid) = *c.types.get(inner) else { return false };
    let i = fid.0 as usize;
    let f = &c.fns[i];
    if !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) || f.recv != Some(sid)
        || f.has_trust || f.has_arena_trust || f.effective_effects().0 != 0 { return false; }
    if f.ret != c.types.str_ && !scalar(c, f.ret) || f.params.iter().any(|p| !scalar(c, p.1)) { return false; }
    let start = sum.stores.partition_point(|e| e.fid < fid.0);
    if !sum.invoke_args[i].is_empty() || sum.stores.get(start).is_some_and(|e| e.fid == fid.0) { return false; }
    let x = sum.fns[i];
    !x.has_defer && (x.mut_p | x.scalar_mut | x.close_p | x.reset_p | x.glob_p | x.glob_mut | x.invoke_p) == 0
}

type Branch = (Option<String>, ExprId, Vec<StmtId>);
fn capture_if(c: &Checked, record: Option<&Summary>, depth: u8, cond: ExprId,
              yes: &[StmtId], elifs: &[Branch], no: &[StmtId]) -> bool {
    let safe = |b: &[StmtId]| capture_block(c, record, b, depth, false);
    let read = |e| capture_use(c, record, e, depth, false);
    read(cond) && safe(yes) && safe(no)
        && elifs.iter().all(|(bind, test, body)| bind.is_none() && read(*test) && safe(body))
}

// A thunk may read borrowed text or call a captured function with owned arguments.
// Check writes inside deferred blocks too. A second closure can outlive this call.
fn capture_use(c: &Checked, record: Option<&Summary>, id: ExprId, depth: u8, forward: bool) -> bool {
    if depth == 0 { return false; }
    let read = |e| capture_use(c, record, e, depth - 1, false);
    match c.program.arena.get_expr(id).0 {
        Expr::Ident(_) => !matches!(c.expr_res.get(&id), Some(ExprRes::Capture(..)))
            || c.ty_of(id) == c.types.str_ || independent_value(c, c.ty_of(id)),
        Expr::Int(_) | Expr::Bool(_) | Expr::Str(_) | Expr::Char(_) => true,
        Expr::Cast { inner, .. } => scalar(c, c.ty_of(*inner)) && scalar(c, c.ty_of(id)) && read(*inner),
        Expr::Field { base, .. } | Expr::Deref(base) | Expr::Unary { inner: base, .. } => read(*base),
        Expr::IfExpr { cond_bind: None, cond, then_body, elifs, else_body } =>
            capture_if(c, record, depth - 1, *cond, then_body, elifs, else_body),
        Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. } => read(*lhs) && read(*rhs),
        Expr::Slice { base, start, end } => read(*base) && start.is_none_or(read) && end.is_none_or(read),
        Expr::StructLit { fields, .. } => fields.iter().all(|f| read(f.value)),
        Expr::Call { callee, args, .. } => {
            if matches!(c.expr_res.get(callee), Some(ExprRes::Capture(..))) {
                if !forward { return false; }
                let Ty::Closure { params, effects, ret, .. } = c.types.get(c.ty_of(*callee)) else {
                    return false;
                };
                if effects.0 & (Effects::MEM.0 | Effects::STATE.0) != 0 || !independent_value(c, *ret)
                    || params.iter().any(|&p| !independent_value(c, p)) { return false; }
            } else if !read(*callee) { return false; }
            let mut text = false;
            if let Some(ExprRes::Fn(fid) | ExprRes::MethodCall { func: fid, .. }) = c.expr_res.get(callee) {
                let f = &c.fns[fid.0 as usize];
                if f.params.len() != args.len() { return false; }
                text = matches!((f.recv, f.name.as_str()),
                    (None, "cmp" | "buf_from") | (Some(_), "push" | "push_byte" | "as_str"))
                    && safety_util::std_short_name(&c.program.modules, f.module) == Some("str")
                    || text_reader(c, *fid);
                // An inline array can supply borrowed storage to a text or slice parameter.
                if !text && (f.has_trust || f.has_arena_trust || f.effective_effects().0 != 0
                    || f.params.iter().any(|p| !independent_value(c, p.1))) { return false; }
                if !text && f.recv.is_some() {
                    let Expr::Field { base, .. } = *c.program.arena.get_expr(*callee).0 else { return false };
                    if !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
                        || !independent_value(c, c.ty_of(base))
                        && !record.is_some_and(|sum| read_method(c, sum, *fid, base)) { return false; }
                }
            } else if !matches!(resolved_call(c, id.0),
                Some(ExprRes::Capture(..) | ExprRes::Builtin(Builtin::Assert))) { return false; }
            args.iter().all(|a| read(a.value) && (text || independent_value(c, c.ty_of(a.value))))
        }
        _ => false,
    }
}

fn capture_block(c: &Checked, record: Option<&Summary>, body: &[StmtId], depth: u8, forward: bool) -> bool {
    use crate::ast::Stmt;
    if depth == 0 { return false; }
    let read = |id| capture_use(c, record, id, depth - 1, false);
    body.iter().all(|&stmt| match c.program.arena.get_stmt(stmt).0 {
        Stmt::Expr(e) => capture_use(c, record, *e, depth - 1, forward && body.len() == 1),
        Stmt::IncDec { target, .. } => scalar(c, c.ty_of(*target)) && read(*target),
        Stmt::Assign { target, value, .. } => {
            let discard = matches!(c.program.arena.get_expr(*target).0, Expr::Ident(n) if n == "_");
            (discard || independent_value(c, c.ty_of(*target)) && read(*target)) && read(*value)
        }
        Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } =>
            capture_if(c, record, depth - 1, *cond, then_body, elifs, else_body),
        Stmt::Defer(block) => capture_block(c, record, block, depth - 1, false),
        _ => false,
    })
}

// A comparator can read a captured table using indices copied from its inputs.
// Keep the two origins distinct. An input pointer may only feed a scalar load.
fn lookup_path(c: &Checked, id: ExprId, helper: bool, depth: u8) -> bool {
    if depth == 0 { return false; }
    let read = |e| lookup_path(c, e, helper, depth - 1);
    match c.program.arena.get_expr(id).0 {
        Expr::Ident(_) if helper => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
        Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Capture(..)))
            && matches!(c.types.get(c.ty_of(id)), Ty::Ptr { is_const: true, .. }),
        Expr::Deref(e) if !helper => scalar(c, c.ty_of(id))
            && matches!(c.expr_res.get(e), Some(ExprRes::Local(_)))
            && matches!(c.types.get(c.ty_of(*e)), Ty::Ptr { is_const: true, .. }),
        Expr::Index { base, idx, .. } => read(*base) && scalar(c, c.ty_of(*idx)) && read(*idx),
        Expr::Field { base, .. } => read(*base),
        Expr::Binary { lhs, rhs, .. } if helper => read(*lhs) && read(*rhs),
        Expr::Str(_) | Expr::Int(_) => true,
        _ => false,
    }
}

fn lookup_result(c: &Checked, sid: StmtId) -> bool {
    use crate::ast::Stmt;
    let read = |e| lookup_path(c, e, true, 24);
    let branch = |body: &[StmtId]| matches!(body, [s] if matches!(c.program.arena.get_stmt(*s).0,
        Stmt::Expr(e) if read(*e)));
    match c.program.arena.get_stmt(sid).0 {
        Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } =>
            elifs.is_empty() && read(*cond) && branch(then_body) && branch(else_body),
        Stmt::Expr(e) => read(*e),
        _ => false,
    }
}

fn lookup_text(c: &Checked, id: ExprId) -> bool {
    use crate::ast::Stmt;
    if c.ty_of(id) != c.types.str_ { return false; }
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(id).0 else {
        return lookup_path(c, id, false, 24);
    };
    let Some(ExprRes::Fn(fid)) = c.expr_res.get(callee) else { return false };
    let f = &c.fns[fid.0 as usize];
    if f.recv.is_some() || f.recv_enum.is_some() || f.ret != c.types.str_ || f.fallible || f.has_trust
        || f.has_arena_trust || f.effective_effects().0 != 0 || f.params.len() != args.len() { return false; }
    for (arg, p) in args.iter().zip(&f.params) {
        if arg.name.is_some() || c.ty_of(arg.value) != p.1 || !lookup_path(c, arg.value, false, 24) { return false; }
        if !scalar(c, p.1) && !matches!(c.types.get(p.1), Ty::Ptr { is_const: true, .. }) { return false; }
    }
    let Some((key, _, reqs, ens, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    if key != fid || !reqs.is_empty() || !ens.is_empty() || body.len() > 8 { return false; }
    let Some((&result, defs)) = body.split_last() else { return false };
    for &sid in defs {
        let e = match *c.program.arena.get_stmt(sid).0 {
            Stmt::DeclVar { value: Some(e), .. } => e,
            Stmt::Assign { target, value, .. } if matches!(c.expr_res.get(&target), Some(ExprRes::Local(_)))
                && scalar(c, c.ty_of(target)) => value,
            _ => return false,
        };
        if !scalar(c, c.ty_of(e)) || !lookup_path(c, e, true, 24) { return false; }
    }
    lookup_result(c, result)
}

fn scalar_lookup(c: &Checked, body: &[StmtId]) -> bool {
    let [sid] = body else { return false };
    let crate::ast::Stmt::Expr(e) = *c.program.arena.get_stmt(*sid).0 else { return false };
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(e).0 else { return false };
    args.len() == 2 && reader_call(c, *callee).is_some() && args.iter().all(|a| lookup_text(c, a.value))
}

#[path = "summary/record_reader.rs"]
pub(super) mod record_reader;

pub(super) fn capture_retains(c: &Checked, fid: FnId, record: Option<&Summary>) -> bool {
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(fid.0 as usize) else { return true };
    if *id != fid || !reqs.is_empty() || !ensures.is_empty() || body.is_empty() { return true; }
    // Only a direct forwarding expression has no intervening capture writes.
    !capture_block(c, record, body, 24, record.is_none()) && (record.is_some() || !scalar_lookup(c, body))
}
