mod calls;
mod contract;
mod statements;

use super::collect::Checker;
use super::fx::*;
pub(super) use super::safety_arena::{ReceiverWrite, SafetySummaries, StoreMat};
use super::safety_cache::FlowInputs;
use super::safety_util::*;
use super::*;

pub(super) struct FlowCtx<'a> {
    pub rb: FlowInputs<'a>,
    pub ra: &'a [u64],
    pub sm: &'a [Box<[u64]>],
    pub sm_a: &'a [Box<[u64]>],
    pub sg: &'a [u64],
    pub cl: &'a [u64],
    pub clp: &'a [u64],
    pub mp: &'a [u64],
    pub am: &'a [u64],
    pub bm: &'a [u64],
    pub is_ar: &'a [bool],
    pub has_ar: &'a [bool],
    pub fg: &'a FxMap<TyId, u64>,
    pub fe: &'a FxMap<TyId, u64>,
    pub record: Option<StmtId>,
    pub ret_ty: TyId,
    pub env: FxMap<String, (u64, u64)>,
    pub direct: FxMap<String, u64>,
    pub pts: FxMap<String, FxSet<String>>,
    pub glob_locals: FxSet<String>,
    pub field_ptrs: FxSet<String>,
    pub interior_ptrs: FxSet<String>,
    pub non_interior_ptrs: FxSet<String>,
    pub cap_env: Vec<(u64, u64)>,
    pub cap_dir: Vec<u64>,
    pub cap_glob: Vec<bool>,
    pub cap_write_b: Vec<u64>,
    pub cap_write_a: Vec<u64>,
    pub addr_caps: u64,
    pub cap_mut: u64,
    pub in_lambda: bool,
    pub all_params: u64,
    pub mut_slots: u64,
    pub record_vec: u64,
    pub has_alloc: bool,
    pub in_trust: bool,
    pub in_arena_trust: bool,
    pub ret: u64,
    pub ret_a: u64,
    pub store: StoreMat,
    pub store_a: StoreMat,
    pub glob: u64,
    pub close: u64,
    pub close_p: u64,
    pub ret_close: u64,
    pub mut_p: u64,
    pub ar_m: u64,
    pub backing_m: u64,
}

#[inline]
fn or_pair(a: (u64, u64), b: (u64, u64)) -> (u64, u64) {
    (a.0 | b.0, a.1 | b.1)
}
#[inline]
fn promote_arena(fl: &FlowCtx<'_>, v: (u64, u64)) -> (u64, u64) {
    if fl.in_arena_trust && fl.has_alloc && v.0 & 1 != 0 { (v.0 & !1, v.1 | 1) } else { v }
}
fn expand_store(store: &mut StoreMat, mut d: u64, vm: u64) {
    while d != 0 {
        let i = d.trailing_zeros() as usize;
        d &= d - 1;
        store[i] |= vm;
    }
}

impl FlowCtx<'_> {
    fn cleanup_input(&mut self, method: FnId, mask: u64) {
        if mask == 0 {
            return;
        }
        let i = method.0 as usize;
        self.rb.observe(i);
        if self.clp[i] & 1 != 0 {
            self.ret_close |= mask;
            self.close_p |= mask;
            self.mut_p |= mask;
        }
    }
}

impl Checker<'_> {
    #[inline]
    pub(super) fn direct_mask(&self, arena: &Arena, id: ExprId, fl: &FlowCtx<'_>) -> u64 {
        self.direct_mask_ext(arena, id, fl, false, 0)
    }

    pub(super) fn expr_flow(&self, arena: &Arena, id: ExprId, fl: &mut FlowCtx<'_>) -> (u64, u64) {
        let v = self.value_flow(arena, id, fl);
        if v.0 != 0
            && let Some(&(method, _)) = self.drops.implicit.temps.get(&id)
        {
            fl.cleanup_input(method, v.0);
        }
        v
    }

    fn value_flow(&self, arena: &Arena, id: ExprId, fl: &mut FlowCtx<'_>) -> (u64, u64) {
        use RuntimeFn as R;
        match arena.get_expr(id).0 {
            Expr::Ident(n) => match self.expr_res.get(&id) {
                Some(ExprRes::Local(_)) => fl.env.get(n).copied().unwrap_or((0, 0)),
                Some(ExprRes::SelfField(..)) => (1, 0),
                Some(ExprRes::WithField(wn, ..)) => fl.env.get(wn).copied().unwrap_or((0, 0)),
                Some(ExprRes::Capture(ci, _)) => {
                    if fl.in_lambda {
                        fl.cap_env.get(*ci).copied().unwrap_or((0, 0))
                    } else {
                        (2, 0)
                    }
                }
                _ => (0, 0),
            },
            Expr::Lambda { body, .. } => self.lambda_flow(arena, id, body, fl),
            Expr::Field { base, name } if name == "ptr" && self.is_ty(*base, |t| matches!(t, Ty::Array { .. })) => {
                self.addr_flow(arena, *base, fl, true)
            }
            Expr::Slice { base, start, end } => {
                for x in [*start, *end].into_iter().flatten() {
                    let _ = self.expr_flow(arena, x, fl);
                }
                self.addr_flow(arena, *base, fl, true)
            }
            Expr::Index { base, idx, .. } => {
                let _ = self.expr_flow(arena, *idx, fl);
                let m = self.expr_flow(arena, *base, fl);
                if self.is_escape_expr_ty(id) { m } else { (0, 0) }
            }
            Expr::ChainedCmp { vals, .. } => {
                for &x in vals {
                    let _ = self.expr_flow(arena, x, fl);
                }
                (0, 0)
            }
            Expr::InList { val, items } => {
                let _ = self.expr_flow(arena, *val, fl);
                for &x in items {
                    let _ = self.expr_flow(arena, x, fl);
                }
                (0, 0)
            }
            Expr::AddrOf(i) => {
                if !fl.in_arena_trust
                    && !self.is_ty(id, |t| matches!(t, Ty::Ptr { is_const: true, .. }))
                    && self.in_ar_place(arena, fl.is_ar, *i)
                {
                    fl.ar_m |= self.place_mask(arena, *i, fl);
                }
                self.addr_flow(arena, *i, fl, true)
            }
            Expr::Try(i) => {
                let r = self.expr_flow(arena, *i, fl);
                if self.try_can_exit(id, *i) {
                    if !fl.in_lambda && let Some(post) = fl.rb.post
                        && post.optional && matches!(self.expr_res.get(&id), Some(ExprRes::OptTry))
                    {
                        post.success.set(true);
                    }
                    fl.ret_close |= fl.close;
                }
                r
            }
            Expr::Cast { inner: i, .. } => {
                let ty = self.expr_ty[id.0 as usize];
                let m = if self.borrow_view(*i, ty) {
                    self.addr_flow(arena, *i, fl, true)
                } else {
                    self.expr_flow(arena, *i, fl)
                };
                if m != (0, 0) && ty != NO_TY && contains_mut_ptr(&self.types, ty, &mut Vec::new()) {
                    fl.mut_slots |= m.0 | m.1;
                }
                m
            }
            Expr::Deref(i) | Expr::Field { base: i, .. } => {
                let base = if fl.record.is_some()
                    || (matches!(arena.get_expr(*i).0, Expr::StructLit { .. })
                        && !self.drops.implicit.temps.contains_key(i))
                {
                    self.projected_pointer(arena, id, fl).unwrap_or(*i)
                } else {
                    *i
                };
                let m = self.expr_flow(arena, base, fl);
                if self.is_escape_expr_ty(id) { m } else { (0, 0) }
            }
            Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } | Expr::Coalesce { lhs, rhs } => {
                let (a, b) = (self.expr_flow(arena, *lhs, fl), self.expr_flow(arena, *rhs, fl));
                or_pair(a, b)
            }
            Expr::Binary { lhs, rhs, .. } => {
                let _ = self.expr_flow(arena, *lhs, fl);
                let _ = self.expr_flow(arena, *rhs, fl);
                (0, 0)
            }
            Expr::Unary { inner, .. } => {
                let _ = self.expr_flow(arena, *inner, fl);
                (0, 0)
            }
            Expr::FStr(ps) => {
                for p in ps {
                    if let FPart::Expr(e, _) = p {
                        let _ = self.expr_flow(arena, *e, fl);
                    }
                }
                (0, 0)
            }
            Expr::ArrayLit(es) => {
                let ty = self.array_element_type(id);
                es.iter().fold((0, 0), |a, &e| or_pair(a, self.binding_flow(arena, e, ty, true, fl)))
            }
            Expr::StructLit { fields, .. } => fields.iter().enumerate().fold((0, 0), |a, (i, f)| {
                let dst = self.view_field_type(arena, id, i, f);
                or_pair(a, self.binding_flow(arena, f.value, dst, self.expr_iface_box.contains_key(&f.value), fl))
            }),
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } => {
                self.if_flow(arena, cond_bind.as_deref(), *cond, then_body, elifs, else_body, fl, false)
            }
            Expr::MatchExpr { scrut, arms } => self.match_flow(arena, *scrut, arms, fl, false),
            Expr::Catch { .. } if fl.clause_paths() => self.clause_catch(arena, id, fl),
            Expr::Catch { inner, arms, propagate } => {
                let im = self.expr_flow(arena, *inner, fl);
                let (c0, mut c_acc, mut acc) = (fl.close, fl.close, im);
                if *propagate && self.catch_has_unhandled(*inner, arms) {
                    fl.ret_close |= c0;
                }
                for a in arms {
                    fl.close = c0;
                    acc = or_pair(acc, self.stmts_flow(arena, &a.body, fl, false));
                    c_acc |= fl.close;
                }
                fl.close = c_acc;
                acc
            }
            Expr::Trust { is_arena, body } => {
                let (pt, pa) = (fl.in_trust, fl.in_arena_trust);
                (fl.in_trust, fl.in_arena_trust) = (true, pa || *is_arena);
                let r = self.stmts_flow(arena, body, fl, false);
                let v = promote_arena(fl, r);
                (fl.in_trust, fl.in_arena_trust) = (pt, pa);
                v
            }
            Expr::Call { callee, args, .. } => match self.expr_res.get(&id) {
                Some(ExprRes::Builtin(Builtin::Store | Builtin::VolatileStore)) if args.len() == 2 => {
                    let (dm, vm) = (self.expr_flow(arena, args[0].value, fl), self.expr_flow(arena, args[1].value, fl));
                    if self.is_global_flow(arena, args[0].value, fl) {
                        fl.glob |= vm.0 | vm.1;
                    }
                    if self.is_escape_expr_ty(args[1].value) {
                        self.propagate_call_store_flow(arena, args[0].value, vm, fl);
                    }
                    fl.mut_slots |= dm.0 | dm.1;
                    if !self.is_interior_ptr(arena, args[0].value, fl) {
                        fl.mut_p |= dm.0 | dm.1;
                    }
                    if !fl.in_arena_trust && self.is_ar_bi(arena, fl.is_ar, fl.has_ar, args[0].value) {
                        fl.ar_m |= dm.0;
                    }
                    expand_store(&mut fl.store, dm.0 | dm.1, vm.0);
                    expand_store(&mut fl.store_a, dm.0 | dm.1, vm.1);
                    (0, 0)
                }
                Some(ExprRes::Builtin(Builtin::Rt(R::Free))) if args.len() == 1 => {
                    let m = self.expr_flow(arena, args[0].value, fl);
                    fl.mut_p |= m.0 | m.1;
                    if !fl.in_arena_trust && self.is_ar_bi(arena, fl.is_ar, fl.has_ar, args[0].value) {
                        fl.ar_m |= m.0;
                    }
                    fl.close |= self.direct_mask(arena, args[0].value, fl);
                    (0, 0)
                }
                Some(ExprRes::Builtin(Builtin::DropVal(cf))) if args.len() == 1 => {
                    if let Some(f) = *cf {
                        self.call_flow(arena, id, Some(args[0].value), f, &[], fl)
                    } else {
                        let _ = self.expr_flow(arena, args[0].value, fl);
                        (0, 0)
                    }
                }
                Some(ExprRes::Builtin(
                    Builtin::Rt(R::Alloc | R::Realloc)
                    | Builtin::Arg
                    | Builtin::Getenv
                    | Builtin::ReadDir
                    | Builtin::RealPath,
                )) => {
                    let is_r = matches!(self.expr_res.get(&id), Some(ExprRes::Builtin(Builtin::Rt(R::Realloc))));
                    for (ai, a) in args.iter().enumerate() {
                        let m = self.expr_flow(arena, a.value, fl);
                        if is_r && ai == 0 {
                            fl.mut_p |= m.0 | m.1;
                            if !fl.in_arena_trust && self.is_ar_bi(arena, fl.is_ar, fl.has_ar, a.value) {
                                fl.ar_m |= m.0;
                            }
                        }
                    }
                    (0, 0)
                }
                Some(ExprRes::Builtin(Builtin::Load | Builtin::VolatileLoad | Builtin::Cast(_))) => {
                    let m = args.first().map_or((0, 0), |a| self.expr_flow(arena, a.value, fl));
                    if m != (0, 0)
                        && self.expr_ty[id.0 as usize] != NO_TY
                        && contains_mut_ptr(&self.types, self.expr_ty[id.0 as usize], &mut Vec::new())
                    {
                        fl.mut_slots |= m.0 | m.1;
                    }
                    m
                }
                Some(ExprRes::EnumConstruct(..)) => {
                    args.iter().fold((0, 0), |a, x| or_pair(a, self.expr_flow(arena, x.value, fl)))
                }
                Some(ExprRes::MethodCall { recv, func }) => self.call_flow(arena, id, Some(*recv), *func, args, fl),
                Some(ExprRes::PushFStr { recv, push_fn, .. }) => self.call_flow(arena, id, *recv, *push_fn, args, fl),
                Some(ExprRes::Fn(func)) => self.call_flow(arena, id, None, *func, args, fl),
                Some(ExprRes::IfaceCall { recv, iface, method }) => {
                    let rm = self.addr_flow(arena, *recv, fl, self.is_escape_expr_ty(id));
                    let cg = (self.types.ifaces[iface.0 as usize].methods[*method].effects.0
                        & (Effects::MEM.0 | Effects::STATE.0))
                        != 0;
                    let (mut all, mut g) = (rm.0 | rm.1, if cg { rm.0 | rm.1 } else { 0 });
                    for a in args {
                        let am = self.expr_flow(arena, a.value, fl);
                        let au = am.0 | am.1;
                        all |= au;
                        if cg && self.is_escape_expr_ty(a.value) {
                            g |= au;
                        }
                    }
                    fl.mut_p |= all;
                    if !fl.in_arena_trust {
                        fl.ar_m |= all;
                    }
                    fl.glob |= g;
                    expand_store(&mut fl.store, all, all);
                    (if self.is_send_expr_ty(id) { 0 } else { all }, 0)
                }
                Some(ExprRes::Builtin(b)) => {
                    let outputs = if matches!(b, Builtin::Rt(r) if r.is_atomic() && *r != R::AtomicLoad) {
                        1
                    } else {
                        b.output_mask()
                    };
                    for (ai, a) in args.iter().enumerate() {
                        let m = self.expr_flow(arena, a.value, fl);
                        if ai < 64 && outputs & (1 << ai) != 0 {
                            if !self.is_interior_ptr(arena, a.value, fl) {
                                fl.mut_p |= m.0 | m.1;
                            }
                            if !fl.in_arena_trust && self.is_ar_bi(arena, fl.is_ar, fl.has_ar, a.value) {
                                fl.ar_m |= m.0;
                            }
                        }
                    }
                    if matches!(b, Builtin::MemCopy) && fl.in_trust && args.len() == 3 {
                        let dp = peel_casts(arena, args[0].value);
                        let dm = self.direct_mask(arena, dp, fl);
                        if dm.is_power_of_two() && self.is_ty(dp, |t| matches!(t, Ty::Ptr { .. })) {
                            fl.close &= !dm;
                        }
                    }
                    (0, 0)
                }
                resolved => {
                    if let Some(f) = self.known_fn(*callee, args.len()) {
                        return self.call_flow(arena, id, None, f, args, fl);
                    }
                    let cm = self.expr_flow(arena, *callee, fl);
                    let ct = self.expr_ty[callee.0 as usize];
                    let cm_u =
                        if ct != NO_TY && matches!(self.types.get(ct), Ty::Closure { .. }) { cm.0 | cm.1 } else { 0 };
                    let external = matches!(resolved, Some(ExprRes::ExternFn(_)));
                    let gm = if external {
                        Some(u64::MAX)
                    } else if ct != NO_TY && matches!(self.types.get(ct), Ty::FnPtr { .. } | Ty::Closure { .. }) {
                        Some(fl.rb.global_mask(fl.fg, ct))
                    } else {
                        None
                    };
                    let em = if cm_u != 0 { fl.rb.global_mask(fl.fe, ct) } else { 0 };
                    let (mut all, mut g, mut env_in) = (0u64, 0u64, 0u64);
                    let indirect = gm.is_some() && !external;
                    for (ai, a) in args.iter().enumerate() {
                        let pt = self.view_param_type(a.value, *callee, resolved, ai);
                        let am = self.binding_flow(arena, a.value, pt, false, fl);
                        let au = am.0 | am.1;
                        all |= au;
                        if let Some(m) = gm
                            && (ai >= 63 || m & (1u64 << (ai + 1)) != 0)
                        {
                            g |= au;
                        }
                        if cm_u != 0 && (ai >= 63 || em & (1u64 << (ai + 1)) != 0) {
                            env_in |= au;
                        }
                        // An unknown callback can close a forwarded pointer to an owner.
                        if indirect
                            && au != 0
                            && self.flow_owner_ptr(a.value, fl)
                            && self.call_arg_is_mut(*callee, resolved, ai)
                        {
                            self.flow_close_arg(arena, id, a.value, fl, false);
                        }
                    }
                    fl.rb.invoke(cm_u, all);
                    self.flow_closure_env_store(arena, *callee, cm_u, env_in, &mut g, fl);
                    if gm.is_some() {
                        // lambda_flow already merged a known nested body's writes.
                        // Its environment also carries captures used only for reads.
                        let known = cm_u != 0 && fl.in_lambda && self.closure_target(*callee).is_some();
                        let writes = if known { all } else { all | cm_u };
                        fl.mut_p |= writes;
                        if !fl.in_arena_trust {
                            fl.ar_m |= writes;
                        }
                        fl.glob |= g;
                        expand_store(&mut fl.store, all, all);
                        (
                            if self.is_send_expr_ty(id) {
                                0
                            } else if self.is_escape_expr_ty(id) {
                                all | cm_u
                            } else {
                                all
                            },
                            0,
                        )
                    } else {
                        (0, 0)
                    }
                }
            },
            _ => (0, 0),
        }
    }

    fn addr_flow(&self, arena: &Arena, mut id: ExprId, fl: &mut FlowCtx<'_>, record_addr: bool) -> (u64, u64) {
        let mut derefed = false;
        loop {
            match arena.get_expr(id).0 {
                Expr::Deref(base) => {
                    derefed = true;
                    id = *base;
                }
                Expr::Field { base, .. } => {
                    derefed |= self.is_ty(*base, |t| matches!(t, Ty::Ptr { .. }));
                    id = if !record_addr || derefed {
                        self.projected_pointer(arena, id, fl).unwrap_or(*base)
                    } else {
                        *base
                    };
                }
                Expr::Index { base, idx, .. } => {
                    let _ = self.expr_flow(arena, *idx, fl);
                    if self.is_ty(*base, |t| matches!(t, Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)) {
                        derefed = true;
                    }
                    id = *base;
                }
                _ => {
                    if record_addr
                        && !derefed
                        && fl.in_lambda
                        && let Some(ExprRes::Capture(ci, _)) = self.expr_res.get(&id)
                    {
                        fl.addr_caps |= super::safety::closure_flow::cap_bit(*ci);
                    }
                    return self.expr_flow(arena, id, fl);
                }
            }
        }
    }
}
