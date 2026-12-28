mod builtin;

use crate::ast::{CallArg, Expr, ExprId};
use crate::check::ExprRes;
use crate::mir::fstr::PushFStrSpec;
use crate::mir::lower::{Lowerer, Val};
use crate::mir::payload::{CallError, ErrorFlow};
use crate::mir::{CallSig, Inst, Local, fn_is_fallible};
use crate::types::{EnumId, ExternId, FnId, IfaceId, Ty, TyId};

fn call_result(sret: Option<Local>, dst: Option<Local>) -> Val {
    match (sret, dst) {
        (Some(a), _) => Val::Addr(a),
        (None, Some(d)) => Val::Scalar(d),
        (None, None) => Val::Void,
    }
}

impl Lowerer<'_> {
    pub(super) fn lower_call(
        &mut self,
        call_id: ExprId,
        callee: ExprId,
        args: &[CallArg],
        ret_ty: TyId,
        flow: ErrorFlow,
    ) -> (Val, Option<CallError>) {
        let c = self.c;
        // Direct calls resolve here. In make()(x), the inner call's resolution
        // belongs to the producer of the function.
        match c.expr_res.get(&call_id) {
            Some(ExprRes::TypeSize(v) | ExprRes::TypeAlign(v)) => return (Val::Scalar(self.const_u64(*v)), None),
            Some(ExprRes::Builtin(b)) => return (self.lower_builtin(*b, args, ret_ty).unwrap_or(Val::Void), None),
            Some(ExprRes::EnumConstruct(eid, vidx)) => return (self.lower_enum_construct(*eid, *vidx, args), None),
            Some(ExprRes::EnumVal(eid, vidx)) => return (self.lower_enum_construct(*eid, *vidx, &[]), None),
            Some(ExprRes::ExternFn(eid)) => return (self.lower_extern_call(call_id, *eid, args), None),
            Some(ExprRes::Fn(fid)) => {
                let s = &c.fns[fid.0 as usize];
                let recv = (s.recv.is_some() || s.recv_enum.is_some()).then_some(self.self_local).flatten();
                return self.lower_user_call(call_id, *fid, recv, args, flow);
            }
            Some(ExprRes::MethodCall { recv, func }) => {
                let rp = self.lower_recv_ptr(*recv);
                if self.terminated { return (Val::Void, None); }
                return self.lower_user_call(call_id, *func, Some(rp), args, flow);
            }
            Some(ExprRes::PushFStr { recv, buf_sid, buf_new, push_buf, close_fn, parts, need_alias_check, .. }) => {
                if let Some(a0) = args.first() && let Expr::FStr(fparts) = c.program.arena.get_expr(a0.value).0 {
                    let v = self.lower_push_fstr(PushFStrSpec {
                        recv: *recv, buf_sid: *buf_sid, buf_new: *buf_new, push_buf: *push_buf,
                        close_fn: *close_fn, part_fns: parts, fparts, need_alias_check: *need_alias_check,
                    });
                    return (v, None);
                }
                return (Val::Void, None);
            }
            Some(ExprRes::IfaceCall { recv, iface, method }) => {
                return (self.lower_iface_call(call_id, *recv, *iface, *method, args), None);
            }
            _ => {}
        }
        let ct = c.ty_of(callee);
        match c.types.get(ct) {
            Ty::FnPtr { params, ret, .. } => {
                return (self.lower_indirect_call(call_id, callee, params, *ret, args, Some(ct)), None);
            }
            Ty::Closure { params, ret, .. } => {
                return (self.lower_indirect_call(call_id, callee, params, *ret, args, None), None);
            }
            _ => {}
        }
        (self.zero_val(ret_ty), None)
    }

    pub(super) fn lower_enum_construct(&mut self, eid: EnumId, vidx: u32, args: &[CallArg]) -> Val {
        let c = self.c;
        let info = &c.types.enums[eid.0 as usize];
        if !info.is_tagged {
            return Val::Scalar(self.const_u64(u64::from(vidx)));
        }
        let dst = self.zero_slot_layout(info.layout);
        let tag = self.const_u64(u64::from(vidx));
        self.store_scalar(dst, tag, info.tag_ty(&self.c.types));
        let fields = &info.variants[vidx as usize].fields;
        for (i, a) in args.iter().enumerate() {
            let fi = a.name.as_ref().and_then(|n| fields.iter().position(|f| f.0 == *n)).unwrap_or(i);
            let Some(v) = self.lower_expr_ok(a.value) else { return Val::Void };
            if let Some(&(_, fty, foff)) = fields.get(fi) {
                let Some(cv) = self.coerce_ok(v, self.c.ty_of(a.value), fty) else { return Val::Void };
                let fa = self.add_imm(dst, foff);
                self.store_val(fa, cv, fty);
            }
        }
        Val::Addr(dst)
    }

    fn lower_ordered_args(
        &mut self,
        call_id: ExprId,
        args: &[CallArg],
        param_tys: impl Fn(usize) -> TyId,
        param_len: usize,
        defaults: &[Option<ExprId>],
        out: &mut Vec<Local>,
    ) -> bool {
        let c = self.c;
        let order = c.call_arg_order.get(&call_id);
        let mut last = args.len().saturating_sub(1);
        let direct = order.is_none() && args.len() == param_len;
        let mut ordered = if direct { Vec::new() } else { vec![None; param_len] };
        for (i, a) in args.iter().enumerate() {
            let pidx = order.and_then(|o| o.get(i).copied()).unwrap_or(i);
            let at = c.ty_of(a.value);
            let pt = if pidx < param_len { param_tys(pidx) } else { at };
            let Some(v) = self.lower_expr_ok(a.value) else { return false };
            let Some(cv) = self.coerce_ok(v, at, pt) else { return false };
            let scalar = c.types.is_scalar(pt);
            let mut arg = cv.as_arg(scalar);
            // The ABI passes aggregates by address. Capture the value before later operands can mutate its source.
            if !scalar && i < last && matches!(v, Val::Addr(src) if src == arg) && self.arg_can_alias(a.value) {
                while i < last && self.arg_read_only(args[last].value) { last -= 1; }
                if i < last {
                    let slot = self.alloc_slot_ty(pt);
                    arg = self.stack_addr(slot);
                    self.store_val(arg, cv, pt);
                }
            }
            if direct { out.push(arg); } else if let Some(slot) = ordered.get_mut(pidx) { *slot = Some(arg); }
        }
        for (i, slot) in ordered.into_iter().enumerate() {
            let pt = param_tys(i);
            let arg = match slot {
                Some(a) => a,
                None => match defaults.get(i).copied().flatten() {
                    Some(def_id) => {
                        let dt = c.ty_of(def_id);
                        let Some(cv) = self.lower_expr_ok(def_id).and_then(|v| self.coerce_ok(v, dt, pt)) else {
                            return false;
                        };
                        cv.as_arg(c.types.is_scalar(pt))
                    }
                    None => self.zero_val(pt).as_arg(c.types.is_scalar(pt)),
                },
            };
            out.push(arg);
        }
        true
    }

    fn lower_extern_call(&mut self, call_id: ExprId, eid: ExternId, args: &[CallArg]) -> Val {
        let c = self.c;
        let info = &c.externs[eid.0 as usize];
        let mut call_args = Vec::with_capacity(info.params.len() + usize::from(!c.types.is_scalar(info.ret)));
        let sret = self.alloc_sret(info.ret, &mut call_args);
        if !self.lower_ordered_args(call_id, args, |i| info.params[i].1, info.params.len(), &[], &mut call_args) {
            return Val::Void;
        }
        let ret = info.ret;
        let dst = (ret != c.types.void && sret.is_none()).then(|| self.new_local());
        self.emit(Inst::ExternCall { dst, func: eid, args: call_args });
        call_result(sret, dst.map(|d| self.normalize_scalar(d, ret)))
    }

    fn alloc_sret(&mut self, ret: TyId, call_args: &mut Vec<Local>) -> Option<Local> {
        (ret != self.c.types.void && !self.c.types.is_scalar(ret)).then(|| {
            let slot = self.alloc_slot_ty(ret);
            let a = self.stack_addr(slot);
            call_args.push(a);
            a
        })
    }

    fn emit_indirect(
        &mut self, callee: Local, fn_ptr: Option<TyId>, ret: TyId, sret: Option<Local>, call_args: Vec<Local>,
    ) -> Val {
        let returns_val = ret != self.c.types.void && sret.is_none();
        let dst = returns_val.then(|| self.new_local());
        let sig = CallSig {
            fn_ptr, params: call_args.len() as u32, returns_val, has_sret: sret.is_some(),
            sret_size: if sret.is_some() { self.c.types.layout(ret).size as u32 } else { 0 },
        };
        self.emit(Inst::CallIndirect { dst, callee, sig, args: call_args });
        call_result(sret, dst)
    }

    fn lower_iface_call(
        &mut self, call_id: ExprId, recv: ExprId, iface: IfaceId, method: usize, args: &[CallArg],
    ) -> Val {
        let c = self.c;
        let r = self.lower_recv_ptr(recv);
        if self.terminated { return Val::Void; }
        let u64_ = c.types.u64_;
        let data = self.load_scalar(r, u64_, false);
        let vtbl_addr = self.add_imm(r, 8);
        let vtbl = self.load_scalar(vtbl_addr, u64_, false);
        let fp_addr = self.add_imm(vtbl, (method as u64) * 8);
        let fp = self.load_scalar(fp_addr, u64_, false);
        let m = &c.types.ifaces[iface.0 as usize].methods[method];
        let mut call_args = Vec::with_capacity(m.params.len() + 2);
        let sret = self.alloc_sret(m.ret, &mut call_args);
        call_args.push(data);
        if !self.lower_ordered_args(call_id, args, |i| m.params[i].1, m.params.len(), &[], &mut call_args) {
            return Val::Void;
        }
        self.emit_indirect(fp, None, m.ret, sret, call_args)
    }

    fn lower_indirect_call(
        &mut self, call_id: ExprId, callee: ExprId, params: &[TyId], ret: TyId, args: &[CallArg], fn_ptr: Option<TyId>,
    ) -> Val {
        let (callee_loc, env_opt) = if fn_ptr.is_none() {
            let a = self.lower_recv_ptr(callee);
            if self.terminated { return Val::Void; }
            let u64_ = self.c.types.u64_;
            let fp = self.load_scalar(a, u64_, false);
            let ea = self.add_imm(a, 8);
            (fp, Some(self.load_scalar(ea, u64_, false)))
        } else {
            let Some(l) = self.lower_scalar_ok(callee) else { return Val::Void };
            (l, None)
        };
        let mut call_args = Vec::with_capacity(args.len() + 2);
        let sret = self.alloc_sret(ret, &mut call_args);
        if let Some(ev) = env_opt { call_args.push(ev); }
        if !self.lower_ordered_args(call_id, args, |i| params[i], params.len(), &[], &mut call_args) {
            return Val::Void;
        }
        self.emit_indirect(callee_loc, fn_ptr, ret, sret, call_args)
    }

    pub(super) fn capture_ptr(&mut self, idx: usize) -> Local {
        let env = self.lookup_var("__env").map(|l| self.read_var(l).as_scalar()).unwrap_or_else(|| self.const_u64(0));
        let slot = if idx == 0 { env } else { self.add_imm(env, (idx as u64) * 8) };
        self.load_scalar(slot, self.c.types.u64_, false)
    }

    pub(super) fn lower_closure(&mut self, thunk: FnId, captures: &[(String, Option<usize>, bool)], ty: TyId) -> Val {
        let u64_ = self.c.types.u64_;
        let dst = self.zero_slot(ty);
        let fp = self.new_local();
        self.emit(Inst::FnAddr(fp, thunk));
        self.store_scalar(dst, fp, u64_);
        if !captures.is_empty() {
            let es = self.alloc_slot((captures.len() as u64) * 8, 8);
            let ea = self.stack_addr(es);
            for (k, (cname, oc, is_s)) in captures.iter().enumerate() {
                let p = if let Some(oi) = *oc { self.capture_ptr(oi) }
                    else if *is_s { self.self_local.unwrap_or_else(|| self.const_u64(0)) }
                    else if let Some(loc) = self.lookup_var(cname) { self.var_addr(loc) }
                    else { self.const_u64(0) };
                let s = if k == 0 { ea } else { self.add_imm(ea, (k as u64) * 8) };
                self.store_scalar(s, p, u64_);
            }
            let da = self.add_imm(dst, 8);
            self.store_scalar(da, ea, u64_);
        }
        Val::Addr(dst)
    }

    fn lower_user_call(
        &mut self, call_id: ExprId, fid: FnId, recv: Option<Local>, args: &[CallArg], flow: ErrorFlow,
    ) -> (Val, Option<CallError>) {
        let c = self.c;
        let csig = &c.fns[fid.0 as usize];
        let payload_types = csig.errs.payload_types();
        let mut call_args = Vec::with_capacity(csig.params.len() + usize::from(recv.is_some()) + payload_types.len());
        let sret = self.alloc_sret(csig.ret, &mut call_args);
        call_args.extend(recv);
        if !self.lower_ordered_args(
            call_id, args, |i| csig.params[i].1, csig.params.len(), &csig.defaults, &mut call_args,
        ) {
            return (Val::Void, None);
        }
        let payload = self.payload_slots(Some(call_id), payload_types, &mut call_args, flow);
        let dst = (csig.ret != self.c.types.void && sret.is_none()).then(|| self.new_local());
        let err = fn_is_fallible(csig).then(|| self.new_local());
        self.emit(Inst::Call { dst, err, func: fid, args: call_args });
        (call_result(sret, dst), err.filter(|_| flow != ErrorFlow::Ignore).map(|tag| CallError { tag, payload }))
    }

    pub(super) fn index_elem_ty(&self, bt: TyId) -> TyId {
        self.c.vec_buf_elem(bt).map(|x| x.2).or_else(|| self.c.types.elem_ty(bt)).unwrap_or(self.c.types.u8_)
    }

    pub(super) fn val_to_slice_addr(&mut self, val: Val, ty: TyId) -> Local {
        if let Ty::Array { len, .. } = *self.c.types.get(ty) {
            let lv = self.const_u64(len);
            self.make_slice(val.as_addr(), lv)
        } else { val.as_addr() }
    }

    pub(super) fn lower_slice_parts(&mut self, id: ExprId, ty: TyId) -> (Local, Local) {
        let Some(v) = self.lower_expr_ok(id) else { return (self.const_u64(0), self.const_u64(0)); };
        self.slice_parts(v, ty)
    }

    pub(super) fn slice_parts(&mut self, v: Val, ty: TyId) -> (Local, Local) {
        if let Some((sid, is_ptr, _)) = self.c.vec_buf_elem(ty) {
            let a = if is_ptr { v.as_scalar() } else { v.as_addr() };
            let (pa, la) = (self.field_addr(a, sid, 0), self.field_addr(a, sid, 1));
            return (self.load_scalar(pa, self.c.types.u64_, false), self.load_scalar(la, self.c.types.u64_, false));
        }
        match *self.c.types.get(ty) {
            Ty::Array { len, .. } => (v.as_addr(), self.const_u64(len)),
            Ty::Str | Ty::Bytes | Ty::Slice { .. } => {
                let a = v.as_addr();
                let p = self.load_scalar(a, self.c.types.u64_, false);
                let la = self.add_imm(a, 8);
                (p, self.load_scalar(la, self.c.types.u64_, false))
            }
            Ty::Ptr { .. } => (v.as_scalar(), self.const_u64(u64::MAX)),
            _ => (self.const_u64(0), self.const_u64(0)),
        }
    }

    pub(super) fn is_bounded_index(&self, ty: TyId) -> bool {
        self.c.types.is_slice_like(ty) || matches!(self.c.types.get(ty), Ty::Array { .. })
            || self.c.vec_buf_elem(ty).is_some()
    }

    pub(super) fn emit_bounds_check(&mut self, bt: TyId, iv: Local, len: Local) {
        if !self.unchecked && self.is_bounded_index(bt) { self.emit_bounds(super::Bound::Index, iv, len); }
    }
}
