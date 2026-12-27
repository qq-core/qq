use crate::ast::{BinOp, Expr, ExprId};
use crate::check::ExprRes;
use crate::mir::lower::{Lowerer, Val};
use crate::mir::{Inst, Local, MBinOp, TRAP_DIV0};
use crate::types::{Ty, TyId};

impl Lowerer<'_> {
    pub(super) fn emit_min_max(&mut self, a: Local, b: Local, ty: TyId, is_max: bool) -> Local {
        if self.c.types.is_float(ty) {
            let cmp = match (ty == self.c.types.f32_, is_max) {
                (true, true) => MBinOp::FGt32,
                (true, false) => MBinOp::FLt32,
                (false, true) => MBinOp::FGt64,
                (false, false) => MBinOp::FLt64,
            };
            let take_b = self.bin(cmp, b, a);
            let res = self.copy_local(a);
            let (b_bb, done_bb) = (self.new_block(), self.new_block());
            self.branch(take_b, b_bb, done_bb);
            self.switch_to(b_bb);
            self.emit(Inst::Copy(res, b));
            self.jump(done_bb);
            self.switch_to(done_bb);
            return res;
        }
        let op = match (self.c.types.is_signed(ty), is_max) {
            (false, false) => MBinOp::MinU,
            (false, true) => MBinOp::MaxU,
            (true, false) => MBinOp::MinS,
            (true, true) => MBinOp::MaxS,
        };
        self.bin(op, a, b)
    }

    fn emit_div_rem(&mut self, a: Local, b: Local, rhs: ExprId, op_ty: TyId, signed: bool, rem: bool) -> Local {
        let raw = match self.c.program.arena.get_expr(rhs).0 {
            Expr::Int(v) => Some(*v),
            _ => match self.c.expr_res.get(&rhs) {
                Some(ExprRes::Const(v)) => Some(*v),
                _ => None,
            },
        };
        let mask = match *self.c.types.get(op_ty) {
            Ty::Int { bits: 8, .. } | Ty::Bool => 0xff,
            Ty::Int { bits: 16, .. } => 0xffff,
            Ty::Int { bits: 32, .. } => 0xffff_ffff,
            _ => u64::MAX,
        };
        if !self.unchecked && !raw.is_some_and(|v| (v & mask) != 0) {
            self.emit_trap_if_zero(b, TRAP_DIV0);
        }
        let op = match (signed, rem) {
            (false, false) => MBinOp::UDiv,
            (false, true) => MBinOp::URem,
            (true, false) => MBinOp::SDiv,
            (true, true) => MBinOp::SRem,
        };
        self.bin(op, a, b)
    }

    pub(in crate::mir) fn emit_arith_op(&mut self, op: BinOp, a: Local, b: Local, rhs: ExprId, op_ty: TyId) -> Local {
        if self.c.types.is_float(op_ty) {
            let mop = match (op, op_ty == self.c.types.f32_) {
                (BinOp::Add, true) => MBinOp::FAdd32,
                (BinOp::Sub, true) => MBinOp::FSub32,
                (BinOp::Mul, true) => MBinOp::FMul32,
                (BinOp::Div, true) => MBinOp::FDiv32,
                (BinOp::Add, false) => MBinOp::FAdd64,
                (BinOp::Sub, false) => MBinOp::FSub64,
                (BinOp::Mul, false) => MBinOp::FMul64,
                (BinOp::Div, false) => MBinOp::FDiv64,
                _ => return a,
            };
            return self.bin(mop, a, b);
        }
        let signed = self.c.types.is_signed(op_ty);
        match op {
            BinOp::Add => self.bin(MBinOp::Add, a, b),
            BinOp::Sub => self.bin(MBinOp::Sub, a, b),
            BinOp::Mul => self.bin(MBinOp::Mul, a, b),
            BinOp::Div => self.emit_div_rem(a, b, rhs, op_ty, signed, false),
            BinOp::Rem => self.emit_div_rem(a, b, rhs, op_ty, signed, true),
            BinOp::And => self.bin(MBinOp::And, a, b),
            BinOp::Or => self.bin(MBinOp::Or, a, b),
            BinOp::Xor => self.bin(MBinOp::Xor, a, b),
            BinOp::Shl => self.bin(MBinOp::Shl, a, b),
            BinOp::Shr => self.bin(if signed { MBinOp::ShrS } else { MBinOp::ShrU }, a, b),
            _ => unreachable!(),
        }
    }

    fn comparison_slice_addr(&mut self, value: Val, ty: TyId) -> Local {
        if self.c.is_str_buf_ty(ty) {
            self.coerce(value, ty, self.c.types.str_).as_addr()
        } else {
            self.val_to_slice_addr(value, ty)
        }
    }

    pub(in crate::mir) fn emit_cmp(&mut self, op: BinOp, lv: Val, lt: TyId, rv: Val, rt: TyId) -> Local {
        use MBinOp as B;
        let types = &self.c.types;
        if matches!(op, BinOp::Eq | BinOp::Ne) {
            let both_ptr = matches!(types.get(lt), Ty::Ptr { .. }) && matches!(types.get(rt), Ty::Ptr { .. });
            if !both_ptr
                && (types.is_slice_like(lt) || types.is_slice_like(rt)
                    || self.c.is_str_buf_ty(lt) || self.c.is_str_buf_ty(rt))
            {
                let elem = [lt, rt].into_iter().find(|&ty| types.is_slice_like(ty))
                    .and_then(|ty| types.elem_ty(ty)).unwrap_or(types.u8_);
                let size = types.layout(elem).size;
                let ls = self.comparison_slice_addr(lv, lt);
                let rs = self.comparison_slice_addr(rv, rt);
                let eq = self.emit_slice_eq(ls, rs, size);
                if op == BinOp::Eq { return eq; }
                let zero = self.const_u64(0);
                return self.bin(B::Eq, eq, zero);
            }
            if lt == rt && matches!(types.get(lt), Ty::Struct(_) | Ty::Array { .. } | Ty::Opt(_)) {
                return self.emit_agg_eq(op, lv, rv, lt);
            }
        }
        if types.is_float(lt) || types.is_float(rt) {
            let fty = if lt == types.f64_ || rt == types.f64_ { types.f64_ } else { types.f32_ };
            let (a, b) = (self.coerce(lv, lt, fty).as_scalar(), self.coerce(rv, rt, fty).as_scalar());
            let mop = match (op, fty == types.f32_) {
                (BinOp::Eq, true) => B::FEq32, (BinOp::Ne, true) => B::FNe32,
                (BinOp::Lt, true) => B::FLt32, (BinOp::Le, true) => B::FLe32,
                (BinOp::Gt, true) => B::FGt32, (BinOp::Ge, true) => B::FGe32,
                (BinOp::Eq, false) => B::FEq64, (BinOp::Ne, false) => B::FNe64,
                (BinOp::Lt, false) => B::FLt64, (BinOp::Le, false) => B::FLe64,
                (BinOp::Gt, false) => B::FGt64, (BinOp::Ge, false) => B::FGe64,
                _ => unreachable!(),
            };
            return self.bin(mop, a, b);
        }
        let signed = types.is_signed(lt) || types.is_signed(rt);
        let mop = match (op, signed) {
            (BinOp::Eq, _) => B::Eq, (BinOp::Ne, _) => B::Ne,
            (BinOp::Lt, false) => B::LtU, (BinOp::Le, false) => B::LeU,
            (BinOp::Gt, false) => B::GtU, (BinOp::Ge, false) => B::GeU,
            (BinOp::Lt, true) => B::LtS, (BinOp::Le, true) => B::LeS,
            (BinOp::Gt, true) => B::GtS, (BinOp::Ge, true) => B::GeS,
            _ => unreachable!(),
        };
        self.bin(mop, lv.as_scalar(), rv.as_scalar())
    }

    pub(in crate::mir) fn emit_slice_eq(&mut self, a_slice: Local, b_slice: Local, elem_sz: u64) -> Local {
        let u64_ = self.c.types.u64_;
        let (ap, bp) = (self.load_scalar(a_slice, u64_, false), self.load_scalar(b_slice, u64_, false));
        let (ala, bla) = (self.add_imm(a_slice, 8), self.add_imm(b_slice, 8));
        let (al, bl) = (self.load_scalar(ala, u64_, false), self.load_scalar(bla, u64_, false));
        let len_eq = self.bin(MBinOp::Eq, al, bl);
        if elem_sz == 0 { return len_eq; }
        let (zero, one) = (self.const_u64(0), self.const_u64(1));
        let res = self.copy_local(zero);
        let (init_bb, head_bb, body_bb) = (self.new_block(), self.new_block(), self.new_block());
        let (eq_bb, done_bb) = (self.new_block(), self.new_block());
        self.branch(len_eq, init_bb, done_bb);
        self.switch_to(init_bb);
        let total = if elem_sz == 1 { al } else { let sc = self.const_u64(elem_sz); self.bin(MBinOp::Mul, al, sc) };
        let idx = self.copy_local(zero);
        self.jump(head_bb);
        self.switch_to(head_bb);
        let more = self.bin(MBinOp::LtU, idx, total);
        self.branch(more, body_bb, eq_bb);
        self.switch_to(body_bb);
        let (aa, ba) = (self.bin(MBinOp::Add, ap, idx), self.bin(MBinOp::Add, bp, idx));
        let (ab, bb) = (self.load_scalar(aa, self.c.types.u8_, false), self.load_scalar(ba, self.c.types.u8_, false));
        let ni = self.bin(MBinOp::Add, idx, one);
        self.emit(Inst::Copy(idx, ni));
        let same = self.bin(MBinOp::Eq, ab, bb);
        self.branch(same, head_bb, done_bb);
        self.switch_to(eq_bb);
        self.emit(Inst::Copy(res, one));
        self.jump(done_bb);
        self.switch_to(done_bb);
        res
    }
}
