use super::call::CallSite;
use super::collect::{BodyExit, Checker};
use super::fx::{FnCtx, NO_TY};
use super::*;

impl Checker<'_> {
    fn check_mem_builtin(&mut self, ctx: &mut FnCtx, b: Builtin, name: &str, call: &CallSite<'_>) -> TyId {
        let mmio = b.is_mmio();
        ctx.used_effects = ctx.used_effects.union(Self::builtin_effects(b));
        let want = if b.is_load() { 1 } else if b == Builtin::MemCopy { 3 } else { 2 };
        self.check_arity(ctx, name, want, call.args.len(), call.span);
        let mut dst_inner = None;
        for (i, a) in call.args.iter().enumerate() {
            let sp = call.arena.get_expr(a.value).1;
            if i == 0 {
                let at = self.check_expr(call.arena, ctx, a.value, None);
                match *self.types.get(at) {
                    Ty::Ptr { inner, .. } if mmio && !self.types.is_int(inner) => {
                        if ctx.report && inner != self.types.error {
                            self.diags.error("E116", sp, format!("'{name}' expects a pointer to an integer register"));
                        }
                        dst_inner = Some(self.types.error);
                    }
                    Ty::Ptr { is_const, inner } => {
                        if (b.is_load() || b.is_store()) && !self.require_value_layout(inner, sp, ctx.report) {
                            dst_inner = Some(self.types.error);
                        } else if is_const && !b.is_load() && ctx.report {
                            self.diags.error("E114", sp, format!("'{name}' cannot write through 'const' pointer"));
                        } else {
                            if mmio && ctx.report { self.check_mmio_alignment(ctx, call.arena, a.value, inner); }
                            dst_inner = Some(inner);
                        }
                    }
                    _ if ctx.report && at != self.types.error => {
                        let got = self.diagnostic_type(at);
                        self.diags.error("E116", sp, format!("'{name}' expects a pointer, got '{got}'"));
                    }
                    _ => {}
                }
            } else if b.is_store() && i == 1 {
                let vt = self.check_expr(call.arena, ctx, a.value, dst_inner);
                if let Some(et) = dst_inner {
                    if ctx.report && self.is_owner_view(vt, et) {
                        let (expected, got) = (self.types.display(et), self.types.display(vt));
                        let msg = format!(
                            "'store' requires an exact '{expected}' value, not an implicit view of '{got}'",
                        );
                        self.diags.error("E116", sp, msg);
                    } else {
                        self.check_builtin_arg(ctx, call, name, i, vt, et);
                    }
                }
            } else if b == Builtin::MemCopy && i == 1 {
                let st = self.check_expr(call.arena, ctx, a.value, None);
                if ctx.report && st != self.types.error && !matches!(self.types.get(st), Ty::Ptr { .. }) {
                    let got = self.diagnostic_type(st);
                    self.diags.error("E116", sp, format!("memcpy source expects a pointer, got '{got}'"));
                }
            } else {
                let lt = self.check_expr(call.arena, ctx, a.value, Some(self.types.u64_));
                if i < want { self.check_builtin_arg(ctx, call, name, i, lt, self.types.u64_); }
            }
        }
        if b.is_load() { dst_inner.unwrap_or(self.types.u64_) } else { self.types.void }
    }

    fn check_cast_operand(&mut self, arena: &Arena, ctx: &mut FnCtx, inner: ExprId, (from, to): (TyId, TyId)) {
        let record = ctx.report && !ctx.in_probe;
        if record { self.mem_casts.remove(&inner); }
        if record && from != NO_TY && to != NO_TY {
            let raw = |ty| matches!(self.types.get(ty), Ty::Ptr { .. } | Ty::Int { bits: 64, .. });
            let callback = |ty| matches!(self.types.get(ty), Ty::FnPtr { errors: None, .. });
            if callback(from) && raw(to) {
                self.fn_values.callback_casts.push((ctx.fn_id, from));
            } else if callback(to) && raw(from) {
                self.fn_values.callback_casts.push((ctx.fn_id, to));
            }
        }
        if from == self.types.void && to != NO_TY {
            let payload = self.types.unwrap_opts(to);
            if payload != self.types.void {
                if ctx.report && payload != self.types.error {
                    let msg = format!("cannot cast a void expression to '{}'", self.diagnostic_type(to));
                    self.diags.error("E116", arena.get_expr(inner).1, msg);
                }
                return;
            }
        }
        if ctx.report && from != NO_TY && to != NO_TY
            && let Ty::Enum(id) = *self.types.get(from)
            && !self.types.enums[id.0 as usize].is_tagged
            && matches!(self.types.get(to), Ty::Int { .. } | Ty::Float { .. } | Ty::Bool)
            && self.explicit_close(from)
        {
            let (name, target) = (self.diagnostic_type(from), self.diagnostic_type(to));
            let msg = format!("cannot cast owning enum '{name}' to '{target}' without skipping 'close()'");
            self.diags.error("E116", arena.get_expr(inner).1, msg);
        }
        if !self.cast_needs_mem(arena, ctx, inner, from, to) { return; }
        if self.types.is_float(to) || self.types.is_float(from) && matches!(self.types.get(to), Ty::Ptr { .. } | Ty::FnPtr { .. }) {
            if ctx.report {
                let msg = format!("cannot cast '{}' to '{}'", self.diagnostic_type(from), self.diagnostic_type(to));
                self.diags.error("E116", arena.get_expr(inner).1, msg);
            }
            return;
        }
        if record { self.mem_casts.insert(inner); }
        ctx.used_effects = ctx.used_effects.union(Effects::MEM);
    }

    pub(super) fn check_cast(&mut self, arena: &Arena, ctx: &mut FnCtx, inner: ExprId, to: TyId, span: Span) -> TyId {
        let target = self.types.unwrap_opts(to);
        let iface = self.types.is_iface(target);
        let none = self.types.is_opt(to) && matches!(arena.get_expr(inner).0, Expr::None);
        let from = self.check_expr(arena, ctx, inner, (iface || to == self.types.str_ || none).then_some(to));
        if iface { self.check_compat_expr(arena, ctx, inner, from, to, span); }
        else {
            if ctx.report && self.packed_arr_exprs.contains(&inner) && self.types.is_slice_like(target) {
                self.diags.error("E116", span, "cannot slice unaligned packed struct field");
            }
            self.check_cast_operand(arena, ctx, inner, (from, to));
        }
        self.closure_store(arena, ctx, inner, to);
        to
    }

    pub(super) fn normalize_call_casts(&mut self, arena: &mut Arena, ctx: &mut FnCtx) {
        for (id, inner, to) in ctx.call_casts.drain(..) {
            let callee = match *arena.get_expr(id).0 {
                Expr::Call { callee, .. }
                    if matches!(self.expr_res.get(&id), Some(ExprRes::Builtin(Builtin::Cast(t))) if *t == to) =>
                    Some(callee),
                Expr::Cast { inner: value, .. } if value == inner => None,
                _ => continue,
            };
            let mut value = inner;
            let view = self.types.unwrap_opt(to).unwrap_or(to);
            if self.types.is_slice_like(view) && self.is_ty(inner, |t| matches!(t, Ty::Struct(_)))
                && self.owner_view(inner, to)
                && self.computed_owner(arena, self.inline_root(arena, inner))
            {
                // An optional still needs its outer cast to construct the present value.
                let slice = Expr::Slice { base: inner, start: None, end: None };
                if view == to {
                    arena.exprs[id.0 as usize].0 = slice;
                    self.expr_res.remove(&id);
                    continue;
                }
                value = arena.expr(slice, arena.get_expr(id).1);
                self.expr_ty.push(view);
                self.expr_has_err.push(false);
            }
            if let Some(callee) = callee {
                let Expr::Ident(name) = arena.get_expr(callee).0 else { continue };
                arena.exprs[id.0 as usize].0 = Expr::Cast { ty: TypeExpr::Named(name.clone()), inner: value };
                self.expr_res.remove(&id);
            } else if let Expr::Cast { inner, .. } = &mut arena.exprs[id.0 as usize].0 { *inner = value; }
        }
    }

    fn check_pos_args(&mut self, ctx: &mut FnCtx, label: &str, want: &[TyId], call: &CallSite<'_>) {
        self.check_arity(ctx, label, want.len(), call.args.len(), call.span);
        for (i, a) in call.args.iter().enumerate() {
            let exp = want.get(i).copied();
            let at = self.check_expr(call.arena, ctx, a.value, exp);
            if at != self.types.str_ && exp == Some(self.types.str_) && self.borrow_format(call.arena, ctx, a.value, at, self.types.str_) { continue; }
            if let Some(et) = exp { self.check_builtin_arg(ctx, call, label, i, at, et); }
        }
    }

    pub(super) fn check_builtin_call(&mut self, ctx: &mut FnCtx, b: Builtin, name: &str, call: &CallSite<'_>) -> TyId {
        self.non_generic(ctx, call);
        if matches!(b, Builtin::SizeOf | Builtin::AlignOf) {
            self.check_arity(ctx, name, 1, call.args.len(), call.span);
            let ty = call.args.first().map_or(self.types.error, |a| {
                self.resolve_type_expr_node(call.arena, ctx, a.value).unwrap_or_else(|| self.check_expr(call.arena, ctx, a.value, None))
            });
            if ty == self.types.error || !self.require_value_layout(ty, call.span, ctx.report) { return self.types.error; }
            ctx.read_only.insert(call.id);
            if ctx.report { let r = self.size_align_res(ty, b == Builtin::SizeOf); self.expr_res.insert(call.id, r); }
            return self.types.u64_;
        }
        if ctx.report { self.expr_res.insert(call.id, ExprRes::Builtin(b)); }
        else if Self::builtin_exits(call.arena, call.id, b) {
            self.body_exits.insert(call.id, BodyExit::Builtin);
        }
        if let Builtin::Cast(t) = b {
            if !call.type_args.is_empty() { return self.check_args_untyped(ctx, call); }
            self.check_arity(ctx, name, 1, call.args.len(), call.span);
            if !self.require_value_layout(t, call.span, ctx.report) { return self.check_args_untyped(ctx, call); }
            if let [arg] = call.args
                && (t == self.types.str_ || t == self.types.bytes || ctx.type_subst.contains_key(name))
            {
                if ctx.report && !ctx.in_probe { ctx.call_casts.push((call.id, arg.value, t)); }
                return self.check_cast(call.arena, ctx, arg.value, t, call.span);
            }
            for a in call.args {
                let at = self.check_expr(call.arena, ctx, a.value, None);
                if call.args.len() == 1 { self.check_cast_operand(call.arena, ctx, a.value, (at, t)); }
            }
            return t;
        }
        if let Builtin::DropVal(_) = b { return self.check_drop_val(ctx, call); }
        if b.is_mem() {
            return self.check_mem_builtin(ctx, b, name, call);
        }
        let (u, i, s, v, bl, f, u8t, w) = (self.types.u64_, self.types.i64_, self.types.str_, self.types.void, self.types.bool_, self.types.f64_, self.types.u8_, self.types.u32_);
        let (sm, im, am, nm, asm) = (Effects::SYNC.union(Effects::MEM), Effects::IO.union(Effects::MEM), Effects::ALLOC.union(Effects::MEM), Effects::NET.union(Effects::MEM), Effects::ALLOC.union(Effects::SYNC).union(Effects::MEM));
        use RuntimeFn as R;
        let (want, ret, eff): (&[TyId], TyId, Effects) = match b {
            Builtin::Rt(R::PrintStr | R::EprintStr) => (&[s], v, Effects::IO),
            Builtin::Rt(R::PrintU) => (&[u], v, Effects::IO),
            Builtin::Rt(R::PrintI) => (&[i], v, Effects::IO),
            Builtin::Rt(R::PrintF) => (&[f], v, Effects::IO),
            Builtin::Rt(R::Alloc) => (&[u], self.types.ptr(false, u8t), am),
            Builtin::Rt(R::Realloc | R::Free) => return self.check_alloc_builtin(ctx, b == Builtin::Rt(R::Realloc), name, call),
            Builtin::Rt(R::WriteFd | R::ReadFd) => { let p = self.types.ptr(b == Builtin::Rt(R::WriteFd), u8t); return self.check_fd_call(ctx, name, &[p, u], call); }
            Builtin::Rt(R::OpenFd) => (&[s, u, u], i, Effects::IO),
            Builtin::Rt(R::CloseFd | R::FileSize) => return self.check_fd_call(ctx, name, &[], call),
            Builtin::Rt(R::TruncateFd) => (&[u, u], i, Effects::IO),
            Builtin::Rt(R::FileSync) => (&[u, bl], i, Effects::IO),
            Builtin::Rt(R::SeekFd) => (&[u, i, i], i, Effects::IO),
            Builtin::Rt(R::PreadFd | R::PwriteFd) => {
                let p = self.types.ptr(b == Builtin::Rt(R::PwriteFd), u8t);
                return self.finish_rt_call(ctx, name, &[u, p, u, u], i, im, call);
            }
            Builtin::Rt(R::Stat) => {
                let words = self.types.array(u, 3);
                let out = self.types.ptr(false, words);
                return self.finish_rt_call(ctx, name, &[if name == "path_stat" { s } else { u }, out], i, Effects::IO, call);
            }
            Builtin::Rt(R::FileExists) => (&[s], bl, Effects::IO),
            Builtin::Rt(R::RemoveFile | R::Mkdir | R::ChmodExec | R::PathKind | R::RemoveDir) => (&[s], i, Effects::IO),
            Builtin::Rt(R::FsAt) => (&[i, u, s, s], i, Effects::IO),
            Builtin::Rt(R::FsLockRange) => (&[i, i, u, u], i, Effects::IO),
            Builtin::ReadDir if call.args.len() == 2 => (&[s, i], self.types.opt(s), Effects::IO.union(Effects::ALLOC)),
            Builtin::Rt(R::Rename) => (&[s, s], i, Effects::IO),
            Builtin::Rt(R::ArgsLen | R::ClockNs | R::GetPid) => (&[], u, Effects::IO),
            Builtin::Rt(R::SignalInstall | R::SignalTake) => (&[], u, Effects::IO.union(Effects::SYNC)),
            Builtin::Rt(R::ResetChildSignal) => (&[], v, Effects::IO),
            Builtin::Rt(R::UnixMs) => (&[], i, Effects::IO),
            Builtin::Arg => (&[u], s, Effects::IO),
            Builtin::Rt(R::RunProc) => { let pu = self.types.ptr(false, u); return self.finish_rt_call(ctx, name, &[pu, pu, u], i, im, call); }
            Builtin::Getenv => (&[s], self.types.opt(s), Effects::IO),
            Builtin::ReadDir | Builtin::RealPath => (&[s], self.types.opt(s), Effects::IO.union(Effects::ALLOC)),
            Builtin::Rt(R::Exit) => (&[u], v, Effects::IO),
            Builtin::Rt(R::AtomicLoad | R::AtomicStore | R::AtomicAdd | R::AtomicSub | R::AtomicXchg | R::AtomicCas) => {
                let pu = self.types.ptr(false, u);
                let (w2, r2): (&[TyId], TyId) = match b { Builtin::Rt(R::AtomicLoad) => (&[pu], u), Builtin::Rt(R::AtomicStore) => (&[pu, u], v), Builtin::Rt(R::AtomicCas) => (&[pu, u, u], u), _ => (&[pu, u], u) };
                self.finish_rt_call(ctx, name, w2, r2, sm, call);
                if ctx.report && let Some(a) = call.args.first() && self.expr_ty[a.value.0 as usize] == pu
                    && let (Expr::AddrOf(place), span) = call.arena.get_expr(a.value)
                    && self.place_qualifiers(call.arena, ctx, *place).1
                {
                    self.diags.error("E116", span, "atomic operation requires an aligned uint");
                }
                return r2;
            }
            Builtin::Rt(R::ThreadSpawn) => {
                ctx.used_effects = ctx.used_effects.union(sm);
                self.check_arity(ctx, name, 2, call.args.len(), call.span);
                let fty = self.types.fn_ptr(vec![u], v);
                for (k, a) in call.args.iter().enumerate() {
                    let t = self.check_expr(call.arena, ctx, a.value, match k { 0 => Some(fty), 1 => Some(u), _ => None });
                    let sp = call.arena.get_expr(a.value).1;
                    if k == 0 && ctx.report && t != u && !self.types.can_widen(t, fty) {
                        self.diags.error("E116", sp, format!("thread_spawn expects 'fn(uint)' or 'uint', got '{}'", self.types.display(t)));
                    } else if k == 1 { self.check_builtin_arg(ctx, call, name, k, t, u); }
                }
                return u;
            }
            Builtin::Rt(R::ThreadJoin) => (&[u], i, sm),
            Builtin::Rt(R::ClockMs) => (&[bl], i, Effects::IO),
            Builtin::Rt(R::SleepNs) => (&[u], v, Effects::SYNC),
            Builtin::Rt(R::MutexLock | R::MutexUnlock | R::CondSignal | R::CondBroadcast) => (&[u], v, sm),
            Builtin::Rt(R::CpuCount) => (&[], u, Effects::IO),
            Builtin::Rt(R::MutexNew | R::CondNew) => (&[], u, asm),
            Builtin::Rt(R::MutexFree | R::CondFree) => (&[u], v, asm),
            Builtin::Rt(R::CondWait) => (&[u, u], v, sm),
            Builtin::Rt(R::CondWaitTimeout) => (&[u, u, u], bl, sm),
            Builtin::Rt(R::TcpConnect) if call.args.len() >= 4 => (&[s, u, bl, i], i, Effects::NET),
            Builtin::Rt(R::TcpConnect) if call.args.len() == 3 => (&[s, u, bl], i, Effects::NET),
            Builtin::Rt(R::TcpListen | R::TcpConnect) => (&[s, u], i, Effects::NET),
            Builtin::Rt(R::TcpLocalPort | R::TcpAccept) => (&[i], i, Effects::NET),
            Builtin::Rt(R::FdSetNonblock) => (&[i, bl], i, Effects::NET),
            Builtin::Rt(R::Udp) => {
                let (pb, pu) = (self.types.ptr(false, u8t), self.types.ptr(false, u));
                return self.finish_rt_call(ctx, name, &[u, pb, pu, u, i], i, nm, call);
            }
            Builtin::Rt(R::Reactor) => { let pu = self.types.ptr(false, u); return self.finish_rt_call(ctx, name, &[u, i, pu, u, i], i, nm, call); }
            Builtin::Rt(R::PollFds) => { let (pi, pu) = (self.types.ptr(false, i), self.types.ptr(false, u)); return self.finish_rt_call(ctx, name, &[pi, pu, pu, u, i], i, nm, call); }
            Builtin::Rt(R::Crc32U8) => (&[w, u8t], w, Effects::EMPTY),
            Builtin::Rt(R::Crc32U32) => (&[w, w], w, Effects::EMPTY),
            Builtin::Rt(R::Crc32U64) => (&[w, u], w, Effects::EMPTY),
            Builtin::Rt(R::Popcnt | R::Clz | R::Ctz | R::Bswap64) => (&[u], u, Effects::EMPTY),
            Builtin::Rt(R::Bswap32) => (&[w], w, Effects::EMPTY),
            Builtin::Rt(R::Umulh) => (&[u, u], u, Effects::EMPTY),
            Builtin::Rt(R::SysRandom) => { let pb = self.types.ptr(false, u8t); return self.finish_rt_call(ctx, name, &[pb, u], i, im, call); }
            Builtin::Rt(R::HashSeed) => (&[], u, Effects::EMPTY),
            Builtin::AsmU32(_) => return self.check_asm_u32_call(ctx, call),
            Builtin::Rt(R::Sha256Block) => return self.check_sha256_block(ctx, call),
            Builtin::Assert => (&[bl], v, Effects::EMPTY),
            Builtin::Trap => (&[], v, Effects::PANIC),
            Builtin::ComptimeError => return self.check_comptime_error(ctx, call),
            Builtin::AlignUp => (&[u, u], u, Effects::EMPTY),
            _ => unreachable!(),
        };
        self.finish_rt_call(ctx, name, want, ret, eff, call)
    }

    pub(super) fn builtin_effects(b: Builtin) -> Effects {
        use RuntimeFn as R;
        match b {
            Builtin::Load | Builtin::Store | Builtin::MemZero | Builtin::MemCopy | Builtin::Rt(R::Sha256Block) => Effects::MEM,
            Builtin::VolatileLoad | Builtin::VolatileStore => Effects::MEM.union(Effects::MMIO),
            Builtin::Rt(R::Alloc | R::Realloc | R::Free) => Effects::ALLOC.union(Effects::MEM),
            Builtin::Rt(R::WriteFd | R::ReadFd | R::PreadFd | R::PwriteFd | R::RunProc | R::SysRandom) => Effects::IO.union(Effects::MEM),
            Builtin::ReadDir | Builtin::RealPath => Effects::IO.union(Effects::ALLOC),
            Builtin::Rt(R::PrintStr | R::EprintStr | R::PrintU | R::PrintI | R::PrintF | R::OpenFd | R::CloseFd
                | R::FileSize | R::FileSync | R::SeekFd | R::Stat | R::FileExists | R::RemoveFile | R::Mkdir
                | R::ChmodExec | R::PathKind | R::RemoveDir | R::Rename | R::FsAt | R::FsLockRange
                | R::ArgsLen | R::ClockNs | R::UnixMs | R::GetPid | R::Exit | R::CpuCount | R::ResetChildSignal)
            | Builtin::Arg | Builtin::Getenv => Effects::IO,
            Builtin::Rt(R::SignalInstall | R::SignalTake) => Effects::IO.union(Effects::SYNC),
            Builtin::Rt(R::AtomicLoad | R::AtomicStore | R::AtomicAdd | R::AtomicSub | R::AtomicXchg | R::AtomicCas
                | R::ThreadSpawn | R::ThreadJoin | R::MutexLock | R::MutexUnlock | R::CondWait | R::CondSignal
                | R::CondBroadcast | R::CondWaitTimeout) => Effects::SYNC.union(Effects::MEM),
            Builtin::Rt(R::MutexNew | R::MutexFree | R::CondNew | R::CondFree) => Effects::ALLOC.union(Effects::SYNC).union(Effects::MEM),
            Builtin::Rt(R::ClockMs) => Effects::IO,
            Builtin::Rt(R::SleepNs) => Effects::SYNC,
            Builtin::Rt(R::PollFds | R::Reactor | R::Udp) => Effects::NET.union(Effects::MEM),
            Builtin::Rt(R::TcpListen | R::TcpConnect | R::TcpLocalPort | R::TcpAccept | R::FdSetNonblock) => Effects::NET,
            Builtin::AsmU32(_) => Effects::MMIO,
            Builtin::Trap => Effects::PANIC,
            _ => Effects::EMPTY,
        }
    }

    fn finish_rt_call(&mut self, ctx: &mut FnCtx, name: &str, want: &[TyId], ret: TyId, eff: Effects, call: &CallSite<'_>) -> TyId {
        ctx.used_effects = ctx.used_effects.union(eff);
        self.check_pos_args(ctx, name, want, call);
        ret
    }
}
