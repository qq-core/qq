use crate::ast::{CallArg, Expr};
use crate::check::Builtin;
use crate::mir::lower::{Lowerer, Val};
use crate::mir::{Inst, Local, MBinOp, MUnOp, RuntimeFn, TRAP_ASSERT, TRAP_USER, Term, fn_is_fallible};
use crate::types::TyId;

impl Lowerer<'_> {
    fn arg_scalar(&mut self, args: &[CallArg], idx: usize) -> Option<Local> {
        match args.get(idx) {
            Some(a) => self.lower_scalar_ok(a.value),
            None => Some(self.const_u64(0)),
        }
    }

    pub(super) fn lower_builtin(&mut self, b: Builtin, args: &[CallArg], ret_ty: TyId) -> Option<Val> {
        let c = self.c;
        let types = &c.types;
        Some(match b {
            Builtin::Assert => {
                match args {
                    [a] if a.name.is_none() && matches!(c.program.arena.get_expr(a.value).0, Expr::Bool(false)) =>
                        self.terminate_with_trap(TRAP_ASSERT, None),
                    [a, ..] => {
                        let cond = self.lower_cond(a.value);
                        if !self.terminated { self.emit_trap_if_zero(cond, TRAP_ASSERT); }
                    }
                    [] => {}
                }
                Val::Void
            }
            Builtin::Trap | Builtin::ComptimeError => {
                self.terminate_with_trap(TRAP_USER, None);
                Val::Void
            }
            Builtin::Load | Builtin::VolatileLoad => {
                let Some(a) = args.first() else { return Some(Val::Scalar(self.const_u64(0))) };
                let ptr = self.lower_scalar_ok(a.value)?;
                let et = types.elem_ty(self.c.ty_of(a.value)).unwrap_or(ret_ty);
                if types.is_scalar(et) { Val::Scalar(self.load_scalar_access(ptr, et, true, b.is_mmio())) } else {
                    let slot = self.alloc_slot_ty(et);
                    let dst = self.stack_addr(slot);
                    self.store_val(dst, Val::Addr(ptr), et);
                    Val::Addr(dst)
                }
            }
            Builtin::Store | Builtin::VolatileStore => {
                let [dst, src, ..] = args else { return Some(Val::Void); };
                let ptr = self.lower_scalar_ok(dst.value)?;
                let et = types.elem_ty(self.c.ty_of(dst.value)).unwrap_or(types.u64_);
                let vv = self.lower_expr_ok(src.value)?;
                if et == types.void { return Some(Val::Void); }
                let val = self.coerce_ok(vv, self.c.ty_of(src.value), et)?;
                if types.is_scalar(et) {
                    self.store_scalar_access(ptr, val.as_scalar(), et, true, b.is_mmio());
                } else {
                    self.store_val(ptr, val, et);
                }
                Val::Void
            }
            Builtin::MemZero => {
                if args.len() >= 2 {
                    let (dst, len) = (self.lower_scalar_ok(args[0].value)?, self.lower_scalar_ok(args[1].value)?);
                    self.emit(Inst::MemZero { dst, len });
                }
                Val::Void
            }
            Builtin::MemCopy => {
                if args.len() >= 3 {
                    let dst = self.lower_scalar_ok(args[0].value)?;
                    let src = self.lower_scalar_ok(args[1].value)?;
                    let len = self.lower_scalar_ok(args[2].value)?;
                    self.emit(Inst::MemCopy { dst, src, len });
                }
                Val::Void
            }
            Builtin::AlignUp => {
                if args.len() < 2 { return Some(Val::Scalar(self.const_u64(0))); }
                let (x, a) = (self.lower_scalar_ok(args[0].value)?, self.lower_scalar_ok(args[1].value)?);
                let res = self.copy_local(x);
                let one = self.const_u64(1);
                let gt = self.bin(MBinOp::GtU, a, one);
                let (align_bb, done_bb) = (self.new_block(), self.new_block());
                self.branch(gt, align_bb, done_bb);
                self.switch_to(align_bb);
                let am1 = self.bin(MBinOp::Sub, a, one);
                let sum = self.bin(MBinOp::Add, x, am1);
                let mask = self.un(MUnOp::BitNot, am1);
                let aligned = self.bin(MBinOp::And, sum, mask);
                self.emit(Inst::Copy(res, aligned));
                self.jump(done_bb);
                self.switch_to(done_bb);
                Val::Scalar(res)
            }
            Builtin::SizeOf => {
                let size = args.first().map_or(0, |a| types.layout(self.c.ty_of(a.value)).size);
                Val::Scalar(self.const_u64(size))
            }
            Builtin::AlignOf => {
                let align = args.first().map_or(1, |a| types.layout(self.c.ty_of(a.value)).align);
                Val::Scalar(self.const_u64(align))
            }
            Builtin::Arg => {
                let idx = self.arg_scalar(args, 0)?;
                let (ptr, len) = (self.new_local(), self.new_local());
                self.emit(Inst::Runtime { dst: Some(ptr), func: RuntimeFn::ArgPtr, args: vec![idx] });
                self.emit(Inst::Runtime { dst: Some(len), func: RuntimeFn::ArgLen, args: vec![idx] });
                Val::Addr(self.make_slice(ptr, len))
            }
            Builtin::Getenv => self.lower_rt_opt_str(RuntimeFn::Getenv, args, ret_ty)?,
            Builtin::ReadDir => self.lower_rt_opt_str(RuntimeFn::ReadDir, args, ret_ty)?,
            Builtin::RealPath => self.lower_rt_opt_str(RuntimeFn::RealPath, args, ret_ty)?,
            Builtin::Cast(t) => match args.first() {
                Some(a) => {
                    let v = self.lower_expr_ok(a.value)?;
                    self.coerce_ok(v, self.c.ty_of(a.value), t)?
                }
                None => self.zero_val(t),
            },
            Builtin::Rt(rf) => self.lower_rt_call(rf, args)?,
            Builtin::AsmU32(w) => {
                let c = self.const_u64(u64::from(w));
                self.emit(Inst::Runtime { dst: None, func: RuntimeFn::AsmU32, args: vec![c] });
                Val::Void
            }
            Builtin::DropVal(close) => {
                let p = self.arg_scalar(args, 0)?;
                if let Some(func) = close {
                    let err = fn_is_fallible(&self.c.fns[func.0 as usize]).then(|| self.new_local());
                    self.emit(Inst::Call { dst: None, err, func, args: vec![p] });
                }
                Val::Void
            }
        })
    }

    fn lower_rt_opt_str(&mut self, func: RuntimeFn, args: &[CallArg], ret_ty: TyId) -> Option<Val> {
        let Some(a) = args.first() else { return Some(self.zero_val(ret_ty)) };
        let (nptr, nlen) = self.lower_slice_parts(a.value, self.c.ty_of(a.value));
        if self.terminated { return None; }
        let out_slot = self.alloc_slot(8, 8);
        let out_len_ptr = self.stack_addr(out_slot);
        let p = self.new_local();
        let mut values = vec![nptr, nlen, out_len_ptr];
        if func == RuntimeFn::ReadDir {
            values.push(if args.len() == 2 { self.arg_scalar(args, 1)? } else { self.const_u64(u64::MAX) });
        }
        self.emit(Inst::Runtime { dst: Some(p), func, args: values });
        let dst = self.zero_slot(ret_ty);
        let (some_bb, done_bb) = (self.new_block(), self.new_block());
        self.branch(p, some_bb, done_bb);
        self.switch_to(some_bb);
        let (u64_, u8_, str_) = (self.c.types.u64_, self.c.types.u8_, self.c.types.str_);
        let len = self.load_scalar(out_len_ptr, u64_, false);
        self.store_scalar(dst, p, u64_);
        let la = self.add_imm(dst, 8);
        self.store_scalar(la, len, u64_);
        let ta = self.opt_tag_addr(dst, str_);
        let one = self.const_u64(1);
        self.store_scalar(ta, one, u8_);
        self.jump(done_bb);
        self.switch_to(done_bb);
        Some(Val::Addr(dst))
    }

    fn push_rt_str(&mut self, args: &[CallArg], idx: usize, out: &mut Vec<Local>) -> Option<()> {
        if let Some(a) = args.get(idx) {
            let (ptr, len) = self.lower_slice_parts(a.value, self.c.ty_of(a.value));
            if self.terminated { return None; }
            out.extend([ptr, len]);
        } else { out.extend([self.const_u64(0); 2]); }
        Some(())
    }

    fn lower_rt_call(&mut self, rf: RuntimeFn, args: &[CallArg]) -> Option<Val> {
        let mut rt_args = Vec::with_capacity(rf.arity());
        match rf {
            RuntimeFn::OpenFd | RuntimeFn::TcpConnect | RuntimeFn::TcpListen
            | RuntimeFn::PrintStr | RuntimeFn::EprintStr | RuntimeFn::FileExists
            | RuntimeFn::RemoveFile | RuntimeFn::Mkdir | RuntimeFn::ChmodExec
            | RuntimeFn::PathKind | RuntimeFn::RemoveDir => {
                // The first argument occupies two runtime slots for its pointer and length.
                self.push_rt_str(args, 0, &mut rt_args)?;
                for i in 1..rf.arity() - 1 { rt_args.push(self.arg_scalar(args, i)?); }
            }
            RuntimeFn::Stat => {
                // The checked path argument may still be an owner implicitly borrowed as str.
                let path = !self.c.types.is_int(self.c.ty_of(args[0].value));
                rt_args.push(self.const_u64(u64::from(path)));
                if path { self.push_rt_str(args, 0, &mut rt_args)?; }
                else { rt_args.push(self.arg_scalar(args, 0)?); rt_args.push(self.const_u64(0)); }
                rt_args.push(self.arg_scalar(args, 1)?);
            }
            RuntimeFn::Rename | RuntimeFn::FsAt => {
                let first = if rf == RuntimeFn::FsAt { 2 } else { 0 };
                for i in 0..first { rt_args.push(self.arg_scalar(args, i)?); }
                for i in first..first + 2 { self.push_rt_str(args, i, &mut rt_args)?; }
            }
            RuntimeFn::PrintF => match args.first() {
                Some(a) => {
                    let v = self.lower_expr_ok(a.value)?;
                    rt_args.push(self.coerce_ok(v, self.c.ty_of(a.value), self.c.types.f64_)?.as_scalar());
                }
                None => rt_args.push(self.const_u64(0)),
            },
            _ => {
                for i in 0..rf.arity() {
                    rt_args.push(self.arg_scalar(args, i)?);
                }
            }
        }
        let dst = rf.returns_val().then(|| self.new_local());
        self.emit(Inst::Runtime { dst, func: rf, args: rt_args });
        if rf == RuntimeFn::Exit {
            self.terminate(Term::Unreachable);
            return Some(Val::Void);
        }
        Some(dst.map_or(Val::Void, Val::Scalar))
    }
}
