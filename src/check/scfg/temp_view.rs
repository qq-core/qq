//! Final proof for an immediate array argument whose elements borrow temporary owners.
use super::{args::actual_args, summary::{Summary, call_store_edges}};
use crate::ast::{Expr, ExprId, Stmt, StmtId};
use crate::check::{Builtin, Checked, ExprRes, FnSig, implicit::Temp};
use crate::types::{Effects, FnId, Ty};

// A missing parameter or a recovered name must never fall back to the source index.
fn direct(c: &Checked, call: ExprId, argument: ExprId, fid: FnId, slot: usize) -> bool {
    let Some((Expr::Call { callee, args, .. }, _)) = c.program.arena.exprs.get(call.0 as usize) else { return false };
    let Some(f) = c.fns.get(fid.0 as usize) else { return false };
    if f.id != fid || args.len() != f.params.len() || args.len() >= 63 || slot > args.len() { return false; }
    if f.recv.is_some_and(|sid| c.types.owned_invoke(sid) == Some(fid))
        || f.defaults.iter().any(Option::is_some) || f.params.iter().any(|p| p.2) { return false; }
    match (c.expr_res.get(callee), c.expr_res.get(&call)) {
        (Some(ExprRes::Fn(a)), Some(ExprRes::Fn(b))) if *a == fid && a == b && f.recv.is_none() && f.recv_enum.is_none() => {}
        (Some(ExprRes::MethodCall { func, recv }), Some(ExprRes::MethodCall { func: b, recv: r }))
            if *func == fid && func == b && recv == r && (f.recv.is_some() || f.recv_enum.is_some())
                && matches!(c.expr_res.get(recv), Some(ExprRes::Local(_) | ExprRes::SelfField(..)))
                && matches!(c.program.arena.get_expr(*recv).0, Expr::Ident(_))
                && matches!(c.program.arena.exprs.get(callee.0 as usize), Some((Expr::Field { base, .. }, _)) if base == recv) => {}
        _ => return false,
    }
    let order = c.call_arg_order.get(&call);
    if order.is_some_and(|o| o.len() != args.len()) || order.is_none() && args.iter().any(|a| a.name.is_some()) { return false; }
    let mut seen = 0u64;
    for (i, a) in actual_args(c, call.0).enumerate() {
        let Some(pi) = a.param else { return false };
        if pi >= args.len() || seen & (1 << pi) != 0 || order.is_some_and(|o| o.get(i) != Some(&pi))
            || (a.expr == argument) != (pi + 1 == slot) { return false; }
        seen |= 1 << pi;
    }
    seen == (1 << args.len()) - 1
}

// Only a scanned body can establish absence of retention. A converged table also
// contains zero-initialized entries for bodyless functions.
fn scanned(c: &Checked, fid: FnId) -> Option<&FnSig> {
    let i = fid.0 as usize;
    let (id, module, req, ens, body) = c.fn_bodies.get(i)?;
    let f = c.fns.get(i)?;
    if *id != fid || *module != f.module || body.is_empty() || !req.is_empty() || !ens.is_empty()
        || f.is_test || c.erased_generated.contains(&fid) || c.drops.helpers.contains_key(&fid) { return None; }
    Some(f)
}

fn input<'a>(c: &'a Checked, sum: &Summary, call: ExprId, argument: ExprId, fid: FnId, slot: usize) -> Option<&'a FnSig> {
    if slot == 0 || !direct(c, call, argument, fid, slot) { return None; }
    let i = fid.0 as usize;
    let f = scanned(c, fid)?;
    let s = *sum.fns.get(i)?;
    let flags = sum.slot_facts(s, slot);
    let key = slot as u32;
    if s.ret_all || s.glob_all || s.wide != 0 || flags.ret_b || flags.ret_a || flags.glob_p || flags.invoke_p
        || flags.write_flags() != 0 || sum.must_close(fid.0, key)
        || slot == 1 && (s.ret_p0_fmask | s.mut_p0_fmask) != 0 { return None; }
    if call_store_edges(c, sum, call.0).iter().any(|e| e.src_slot == key || e.dst_slot == key)
        || sum.invoke_args.get(i)?.iter().any(|e| e.source_slot == key || e.callback_slot == key)
        || sum.close_paths.get(i)?.iter().any(|e| e.slot == key || e.callback == key)
        || sum.capture_writes.get(i)?.iter().any(|e| e.slot == key) { return None; }
    Some(f)
}

fn typed(f: &FnSig) -> bool {
    !f.has_trust && !f.has_arena_trust && (f.declared_effects.0 | f.inferred_effects.0) & Effects::MEM.0 == 0
}

fn plain(f: &FnSig) -> bool {
    typed(f) && (f.declared_effects.0 | f.inferred_effects.0) & Effects::STATE.0 == 0
}

fn sdk_buffer(c: &Checked, f: &FnSig) -> bool {
    f.recv.is_none() && f.recv_enum.is_none() && !f.fallible && f.errs.is_empty() && c.is_str_buf_ty(f.ret)
        && matches!(c.types.get(f.ret), Ty::Struct(s) if c.types.structs[s.0 as usize].module == f.module)
}

fn constructor(c: &Checked, f: &FnSig) -> bool {
    sdk_buffer(c, f) && (f.name == "buf_new" && f.params.is_empty()
        || f.name == "buf_with_cap" && f.params.len() == 1 && f.params[0].1 == c.types.u64_)
}

fn buffer_push(c: &Checked, f: &FnSig, base: ExprId) -> bool {
    f.name == "push" && !f.fallible && f.errs.is_empty() && f.ret == c.types.void
        && f.params.len() == 1 && f.params[0].1 == c.types.str_ && c.is_str_buf_ty(c.ty_of(base))
        && matches!(c.types.get(c.ty_of(base)), Ty::Struct(s) if Some(*s) == f.recv && c.types.structs[s.0 as usize].module == f.module)
}

fn readable(c: &Checked, ty: crate::types::TyId) -> bool {
    matches!(c.types.get(ty), Ty::Str | Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
        || matches!(c.types.get(ty), Ty::Slice { inner, is_const: true } if *inner == c.types.str_)
}

// Stay within the summary walk's coverage. Deferred bodies, iterator bindings
// and failure payloads need independent provenance before they can be admitted.
struct Coverage<'a> { c: &'a Checked, sum: &'a Summary, budget: usize, cutover: bool }

impl Coverage<'_> {
    fn block(&mut self, body: &[StmtId]) -> bool {
        let c = self.c;
        let arena = &c.program.arena;
        body.iter().all(|&id| {
            if self.budget == 0 || arena.fail_payloads.contains_key(&id) { return false; }
            self.budget -= 1;
            match arena.get_stmt(id).0 {
                Stmt::Expr(e) | Stmt::Return(Some(e)) | Stmt::DeclVar { value: Some(e), .. } => self.value(*e),
                Stmt::Return(None) | Stmt::Fail(_) => true,
                Stmt::Assign { target, value, .. } => matches!(arena.get_expr(*target).0, Expr::Ident(_))
                    && matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                    && self.value(*value),
                Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } => self.value(*cond) && self.block(then_body)
                    && elifs.iter().all(|(bind, e, b)| bind.is_none() && self.value(*e) && self.block(b)) && self.block(else_body),
                _ => false,
            }
        })
    }

    fn value(&mut self, id: ExprId) -> bool {
        if self.budget == 0 { return false; }
        self.budget -= 1;
        let c = self.c;
        match c.program.arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) => true,
            Expr::Ident(_) if c.is_str_buf_ty(c.ty_of(id)) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
            Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_) | ExprRes::SelfField(..)
                | ExprRes::Const(_) | ExprRes::ConstStr(_))),
            Expr::Field { base, .. } => matches!(c.expr_res.get(&id), Some(ExprRes::SliceLen)) && self.value(*base),
            Expr::Unary { inner, .. } => self.value(*inner),
            Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. } => self.value(*lhs) && self.value(*rhs),
            Expr::Call { args, .. } if args.is_empty() => {
                let Some(&ExprRes::Fn(fid)) = c.expr_res.get(&id) else { return false };
                direct(c, id, id, fid, 0) && scanned(c, fid).is_some_and(|f| constructor(c, f))
            }
            Expr::Call { args, .. } if args.len() == 1 => self.value(args[0].value) && self.call(id, args[0].value),
            _ => false,
        }
    }

    // A named buffer has its own binding cleanup. A nested temporary needs
    // a separate pending close at the call where it is converted to a string.
    fn argument(&self, arg: ExprId, pt: crate::types::TyId) -> bool {
        let c = self.c;
        let ty = c.ty_of(arg);
        if ty == pt { return true; }
        let local = matches!(c.program.arena.get_expr(arg).0, Expr::Ident(_)) && matches!(c.expr_res.get(&arg), Some(ExprRes::Local(_)));
        if matches!(c.types.get(pt), Ty::Slice { inner, is_const: true } if *inner == c.types.str_) {
            return local && matches!(c.types.get(ty), Ty::Array { inner, .. } if *inner == c.types.str_);
        }
        pt == c.types.str_ && c.is_str_buf_ty(ty) && matches!(c.types.get(ty), Ty::Struct(_))
            && (local || matches!(c.program.arena.get_expr(arg).0, Expr::Call { .. })
                && (self.cutover || matches!(c.drops.implicit.temps.get(&arg), Some((_, Temp::Pending)))))
    }

    fn call(&mut self, id: ExprId, arg: ExprId) -> bool {
        let c = self.c;
        let (fid, recv) = match c.expr_res.get(&id) {
            Some(ExprRes::Builtin(Builtin::Assert)) => return true,
            Some(ExprRes::Fn(fid)) => (*fid, None),
            Some(ExprRes::MethodCall { func, recv }) => (*func, Some(*recv)),
            _ => return false,
        };
        let Some(f) = input(c, self.sum, id, arg, fid, 1) else { return false };
        let param = f.params[0].1;
        if f.fallible || !f.errs.is_empty() || !self.argument(arg, param) { return false; }
        // The only raw operation on a forwarded string is a resolved SDK copy.
        if let Some(base) = recv { return buffer_push(c, f, base); }
        if constructor(c, f) { return true; }
        if !plain(f) || !readable(c, param) { return false; }
        let result = f.ret == c.types.void || matches!(c.types.get(f.ret), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
            || sdk_buffer(c, f) && f.name == "buf_from";
        result && self.block(&c.fn_bodies[fid.0 as usize].4)
    }
}

pub(crate) fn accepts(c: &Checked, sum: &Summary, call: ExprId, argument: ExprId, fid: FnId, slot: usize, cutover: bool) -> bool {
    if !sum.converged || sum.fns.len() != c.fns.len() || sum.indexed_stores != sum.stores.len() { return false; }
    let Some(f) = input(c, sum, call, argument, fid, slot) else { return false };
    if !typed(f) || !matches!(c.types.get(f.params[slot - 1].1), Ty::Slice { inner, is_const: true } if *inner == c.types.str_) { return false; }
    let Some((Expr::ArrayLit(elems), _)) = c.program.arena.exprs.get(argument.0 as usize) else { return false };
    if elems.is_empty() || !matches!(c.types.get(c.ty_of(argument)), Ty::Array { inner, len } if *inner == c.types.str_ && *len == elems.len() as u64) {
        return false;
    }
    Coverage { c, sum, budget: 128, cutover }.block(&c.fn_bodies[fid.0 as usize].4)
}

// A returned parameter, receiver or global is not independent storage.
pub(in crate::check) fn producer(c: &Checked, sum: &Summary, item: ExprId, cutover: bool) -> bool {
    let ty = c.ty_of(item);
    if !c.is_str_buf_ty(ty) || !matches!(c.types.get(ty), Ty::Struct(_)) { return false; }
    let call = match *c.program.arena.get_expr(item).0 { Expr::Try(e) => e, _ => item };
    let Some(&ExprRes::Fn(fid) | &ExprRes::MethodCall { func: fid, .. }) = c.expr_res.get(&call) else { return false };
    let i = fid.0 as usize;
    if !direct(c, call, call, fid, 0) { return false; }
    let Some(f) = scanned(c, fid) else { return false };
    let Some(s) = sum.fns.get(i) else { return false };
    if f.ret != ty || s.ret_all || (s.ret_a | s.ret_b) != 0 || s.wide != 0
        || sum.return_globals.get(i).is_some_and(|g| !g.is_empty()) { return false; }
    let mut proof = Coverage { c, sum, budget: 128, cutover };
    // A producer may itself take a view. Require an independent pending close
    // for an inner buffer, and check nested literals at their own call boundary.
    for a in actual_args(c, call.0) {
        let Some(pi) = a.param else { return false };
        let pt = f.params[pi].1;
        if let Expr::ArrayLit(items) = c.program.arena.get_expr(a.expr).0 {
            if !matches!(c.types.get(pt), Ty::Slice { inner, is_const: true } if *inner == c.types.str_) { return false; }
            if !c.drops.call_views.contains_key(&a.expr) && !items.iter().all(|&e| matches!(c.program.arena.get_expr(e).0, Expr::Str(_))) { return false; }
            continue;
        }
        if !proof.argument(a.expr, pt) || !proof.value(a.expr) { return false; }
    }
    constructor(c, f) || plain(f) && f.params.iter().all(|p| readable(c, p.1)) && proof.block(&c.fn_bodies[i].4)
}
