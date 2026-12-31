//! Evaluate the receiver and arguments in source order before dispatch.
use super::*;
use crate::ast::CallArg;
use crate::check::{Builtin, fstr};

fn is_send_call(name: &str) -> bool {
    crate::check::safety_util::is_channel_send(name) || matches!(name,
        "go" | "go_void" | "spawn" | "pool_spawn" | "pool_submit" | "for_each" | "map" | "reduce"
        | "join" | "join2" | "shared" | "shared_lock" | "locked" | "oneshot" | "with" | "with_mut" | "chan")
}

impl Walker<'_> {
    fn coerce_argument(&mut self, id: ExprId, pi: usize, ty: Option<TyId>, val: u32) -> u32 {
        let Some(t) = ty else { return val };
        if self.view_target(id, t) {
            let dst = self.temp();
            let p = self.bind_temp(id, val);
            self.expr_op(id, op(SC_BORROW).data(dst, val, p).aux(pi as u32).flag(true));
            return dst;
        }
        if self.facts.moves(t) {
            let p = self.source_place(id, val);
            if self.cfg.places.get(p as usize).is_some_and(|p| p.root_kind != SC_ROOT_TEMP) {
                let dst = self.temp();
                self.expr_op(id, op(SC_MOVE).data(dst, p, SC_NO).aux(pi as u32));
                return dst;
            }
            self.consume_temp(val);
        }
        val
    }

    fn address_argument(&self, mut id: ExprId) -> Option<ExprId> {
        let types = &self.c.types;
        loop {
            match *self.expr(id) {
                Expr::AddrOf(_) => return Some(id),
                Expr::Cast { inner, .. } => {
                    let from = types.get(types.unwrap_opts(self.c.ty_of(inner)));
                    let to = types.get(types.unwrap_opts(self.c.ty_of(id)));
                    if !matches!((from, to), (Ty::Ptr { inner: a, .. }, Ty::Ptr { inner: b, .. }) if a == b) {
                        return None;
                    }
                    id = inner;
                }
                _ => return None,
            }
        }
    }

    // Only a direct call can establish the temporary's cleanup scope. An
    // indirect callback may already have a physical outcome type here.
    fn scoped_address(&self, call: ExprId, arg: args::ActualArg, i: usize, formal: TyId) -> bool {
        let Expr::AddrOf(mut inner) = *self.expr(arg.expr) else { return false };
        let callee = summary::resolved_call(self.c, call.0);
        let Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) = callee else { return false };
        if fstr::independent_result(&self.c.types, &self.c.fns[f.0 as usize]) {
            if matches!(self.c.types.get(formal), Ty::Ptr { is_const: true, .. }) { return true; }
            // An owning temporary receiver shares its cleanup with direct
            // formatted borrows. The call checks the effects of every slot.
            if matches!(self.c.types.get(formal), Ty::Ptr { .. })
                && matches!(self.expr(inner), Expr::FStr(_))
                && let Some(ExprRes::MethodCall { recv, .. }) = callee
                && self.temp_drops.iter().skip(self.temp_base).any(|(e, _)| e == recv) {
                return true;
            }
        }
        let Some(sum) = self.defer_sum else { return false };
        if !sum.must_close(f.0, (arg.param.unwrap_or(i) + 1) as u32) { return false; }
        while let Expr::Try(source) = *self.expr(inner) { inner = source; }
        if !self.facts.owns(self.c.ty_of(inner)) { return false; }
        // Only the formatting guard can close this argument before dispatch.
        match self.expr(inner) {
            Expr::FStr(_) => {
                if matches!(self.c.expr_res.get(&inner), Some(ExprRes::FStr {
                    mode: crate::check::FStrMode::ArgGuard, close_fn: Some(_), ..
                })) { return true; }
            }
            Expr::StructLit { .. } | Expr::Call { .. } => {}
            _ => return false,
        }
        !args::actual_args(self.c, call.0).skip(i + 1).any(|a| fstr::may_exit(&self.c.program.arena, a.expr))
    }

    fn arguments(&mut self, id: ExprId) -> (u32, u32) {
        let args = args::actual_args(self.c, id.0);
        let n = args.len();
        let start = self.cfg.values.len();
        self.cfg.values.resize(start + n, SC_NO);
        for (i, arg) in args.enumerate() {
            let ty = args::parameter_ty(self.c, id.0, arg.param);
            let first = self.cfg.ops.len();
            let val = self.input(arg.expr, ty.is_some_and(|t| self.facts.moves(t)));
            // Diagnose at the address even if a later operand exits before dispatch.
            if val != SC_NO && matches!(self.expr(arg.expr), Expr::AddrOf(_) | Expr::Cast { .. })
                && let Some(formal) = ty.filter(|&t| t != crate::check::fx::NO_TY)
                && matches!(self.c.types.get(self.c.types.unwrap_opts(formal)), Ty::Ptr { .. })
                && let Some(address) = self.address_argument(arg.expr)
                && !self.scoped_address(id, arg, i, formal)
                && let Some(borrow) = self.cfg.ops[first..].iter_mut().rev()
                    .find(|op| op.kind == SC_BORROW && op.origin_expr == address.0)
            {
                borrow.target2 = SC_ADDRESS_RESULT_REQUIRES_OWNER;
            }
            self.cfg.values[start + i] = self.coerce_argument(arg.expr, arg.param.unwrap_or(i), ty, val);
        }
        (start as u32, n as u32)
    }

    // Indexing has no resolution entry. Preserve a projection only when its
    // storage is reached through the receiver or a pointer or slice parameter.
    // A by-value parameter can contain storage in the callee frame.
    fn indexed_receiver(&mut self, id: ExprId) -> u32 {
        let Expr::Index { base, checked: false, .. } = *self.expr(id) else { return SC_NO };
        let mut base = base;
        for _ in 0..64 {
            match *self.expr(base) {
                Expr::Field { base: inner, .. } | Expr::Index { base: inner, checked: false, .. }
                | Expr::Deref(inner) => base = inner,
                Expr::Ident(_) => {
                    let borrowed = match self.c.expr_res.get(&base) {
                        Some(ExprRes::SelfField(..)) => true,
                        Some(ExprRes::Local(name)) if name == "self" && self.receiver_binding() => true,
                        Some(ExprRes::Local(name)) => !self.bindings.iter().any(|(local, _)| *local == name)
                            && self.params().iter().any(|(param, ty, _)| param == name
                                && matches!(self.c.types.get(*ty), Ty::Ptr { .. } | Ty::Slice { .. })),
                        _ => false,
                    };
                    return if borrowed { self.receiver_place(id) } else { SC_NO };
                }
                _ => return SC_NO,
            }
        }
        SC_NO
    }

    fn receiver(&mut self, base: ExprId) -> u32 {
        match self.c.expr_res.get(&base) {
            None | Some(ExprRes::None) => self.indexed_receiver(base),
            Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. } | ExprRes::Builtin(_)
                | ExprRes::ExternFn(_) | ExprRes::EnumVal(..) | ExprRes::Const(_) | ExprRes::FloatConst(_)
                | ExprRes::ConstStr(_) | ExprRes::ConstArray(_)) => SC_NO,
            _ => self.receiver_place(base),
        }
    }

    // An explicit close consumes this operand's own cleanup entry in evaluation order.
    fn take_close_temp(&mut self, id: ExprId) -> Option<u32> {
        let start = self.temp_base;
        let index = self.temp_drops.get(start..)?.iter().rposition(|&(expr, _)| expr == id)?;
        Some(self.temp_drops.remove(start + index).1)
    }

    pub(super) fn call(&mut self, id: ExprId, callee: ExprId, args: &[CallArg]) -> u32 {
        // Type queries never evaluate their operands.
        if matches!(self.c.expr_res.get(&id), Some(ExprRes::TypeSize(_) | ExprRes::TypeAlign(_))) {
            let dst = self.temp();
            self.expr_op(id, op(SC_ASSIGN).data(dst, SC_NO, SC_NO));
            return dst;
        }
        let (name, recv) = match self.expr(callee) {
            Expr::Ident(n) => (n.as_str(), None),
            Expr::Field { base, name } if !summary::fn_field(self.c, callee) => (name.as_str(), Some(*base)),
            _ => ("", None),
        };
        let recv = recv.map(|r| self.binding_base(r, self.c.ty_of(r)));
        let mut place = recv.map_or(SC_NO, |r| self.receiver(r));
        if recv.is_none() && let Some(ExprRes::Fn(f)) = self.c.expr_res.get(&callee)
            && self.c.fns.get(f.0 as usize).is_some_and(|f| f.recv.is_some() || f.recv_enum.is_some())
        { place = self.root(SC_ROOT_PARAM, 0); }
        let cal = self.expr_value(callee);
        let (start, n) = self.arguments(id);
        let dst = self.temp();
        if self.cfg.places.get(place as usize).is_some_and(|p| p.root_kind == SC_ROOT_TEMP)
            || (place == SC_NO && recv.is_some() && matches!(summary::resolved_call(self.c, id.0),
                Some(ExprRes::MethodCall { .. } | ExprRes::IfaceCall { .. }))) {
            place = recv.map_or(cal, |base| self.projected_owner(base, place, cal));
        }
        let mut call = match name {
            _ if summary::closes_value(self.c, id.0) => {
                let p = if let Some(base) = recv {
                    self.take_close_temp(base).unwrap_or_else(|| self.bind_temp(base, cal))
                } else if place != SC_NO { place
                } else if let Some(a) = args::actual_args(self.c, id.0).next() {
                    match self.expr(a.expr) {
                        Expr::AddrOf(x) => self.take_close_temp(*x)
                            .unwrap_or_else(|| self.bind_temp(*x, self.cfg.values[start as usize])),
                        _ => self.source_place(a.expr, self.cfg.values[start as usize]),
                    }
                } else { cal };
                op(SC_CLOSE).data(dst, p, p).aux(SC_NO)
            }
            "write" | "take" | "take_live" | "drop_in_place" | "drop_live"
                if recv.is_some_and(|r| self.uninit(self.c.ty_of(r))) => {
                let sub = if name == "write" { SC_UNINIT_WRITE } else { SC_UNINIT_TAKE };
                let p = self.place(recv.unwrap());
                op(SC_UNINIT).sub(sub).data(dst, cal, p).aux(start).targets(n, 0)
            }
            _ => {
                if is_send_call(name) { self.expr_op(id, op(SC_CHECK_SEND).sub(1).aux(id.0)); }
                op(SC_CALL).data(dst, cal, place).aux(start).targets(n, 0)
            }
        };
        if call.kind == SC_CLOSE { call.flags = self.borrowed_payload(call.place); }
        self.expr_op(id, call);
        let ty = self.c.ty_of(id);
        if self.facts.send(ty) {
            self.expr_op(id, op(SC_CHECK_SEND).sub(2).data(SC_NO, dst, SC_NO).aux(ty.0));
        }
        let diverges = match summary::resolved_call(self.c, id.0) {
            Some(ExprRes::Builtin(Builtin::Trap | Builtin::ComptimeError | Builtin::Rt(crate::mir::RuntimeFn::Exit))) => true,
            Some(ExprRes::Builtin(Builtin::Assert)) => args.len() == 1
                && args[0].name.is_none() && matches!(self.expr(args[0].value), Expr::Bool(false)),
            _ => false,
        };
        if diverges {
            self.expr_op(id, op(SC_EXIT).sub(SC_RETURN).flag(true));
        } else { self.add_temp_drop(id, dst); }
        dst
    }
}
