use super::collect::Checker;
use super::fx::{ConstVal, FnCtx, NO_TY};
use super::*;

mod array;
mod eval;

pub(super) const MODE_CMP: u8 = 16;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) struct ExactInt {
    pub mag: u64,
    pub neg: bool,
    pub ovf: bool,
}

impl ExactInt {
    pub(super) const fn u64(v: u64) -> Self {
        Self { mag: v, neg: false, ovf: false }
    }
    pub(super) const fn neg(self) -> Self {
        Self { mag: self.mag, neg: self.mag != 0 && !self.neg, ovf: self.ovf }
    }
    pub(super) const fn raw(self) -> u64 {
        if self.neg { 0u64.wrapping_sub(self.mag) } else { self.mag }
    }
    pub(super) const fn to_i128(self) -> i128 {
        if self.neg { -(self.mag as i128) } else { self.mag as i128 }
    }
    pub(super) const fn fits(self, bits: u8, signed: bool) -> bool {
        if self.ovf {
            return false;
        }
        if signed {
            let lim = 1u64 << (bits - 1);
            if self.neg { self.mag <= lim } else { self.mag < lim }
        } else {
            (!self.neg || self.mag == 0) && (bits >= 64 || self.mag < (1u64 << bits))
        }
    }
    pub(super) fn from_i64(v: i64, ovf: bool) -> Self {
        if v < 0 {
            Self { mag: 0u64.wrapping_sub(v as u64), neg: true, ovf }
        } else {
            Self { mag: v as u64, neg: false, ovf }
        }
    }
    fn overflow(raw: u64) -> Self {
        Self { mag: raw, neg: false, ovf: true }
    }

    fn add(a: Self, b: Self) -> Self {
        if a.ovf || b.ovf {
            return Self::overflow(a.raw().wrapping_add(b.raw()));
        }
        if a.neg == b.neg {
            let (mag, ovf) = a.mag.overflowing_add(b.mag);
            Self { mag, neg: (mag != 0 || ovf) && a.neg, ovf }
        } else if a.mag == b.mag {
            Self::u64(0)
        } else if a.mag > b.mag {
            Self { mag: a.mag - b.mag, neg: a.neg, ovf: false }
        } else {
            Self { mag: b.mag - a.mag, neg: b.neg, ovf: false }
        }
    }
    fn mul(a: Self, b: Self) -> Self {
        if a.ovf || b.ovf {
            return Self::overflow(a.raw().wrapping_mul(b.raw()));
        }
        if a.mag == 0 || b.mag == 0 {
            return Self::u64(0);
        }
        let p = u128::from(a.mag) * u128::from(b.mag);
        Self { mag: p as u64, neg: a.neg != b.neg, ovf: p > u128::from(u64::MAX) }
    }
    fn div_rem(a: Self, b: Self, rem: bool) -> Option<Self> {
        if a.ovf || b.ovf || b.mag == 0 {
            return None;
        }
        let mag = if rem { a.mag % b.mag } else { a.mag / b.mag };
        Some(Self { mag, neg: mag != 0 && if rem { a.neg } else { a.neg != b.neg }, ovf: false })
    }
    fn cmp_ord(a: Self, b: Self) -> std::cmp::Ordering {
        match (a.neg, b.neg) {
            (true, false) => std::cmp::Ordering::Less,
            (false, true) => std::cmp::Ordering::Greater,
            (true, true) => b.mag.cmp(&a.mag),
            (false, false) => a.mag.cmp(&b.mag),
        }
    }
    fn disp(self) -> String {
        if self.ovf {
            "overflow".into()
        } else if self.neg {
            format!("-{}", self.mag)
        } else {
            format!("{}", self.mag)
        }
    }
}

pub(super) type EvalRes = (ConstVal, TyId, Option<ExactInt>, bool);

impl Checker<'_> {
    pub(super) fn step_consts(&mut self, arena: &Arena, modules: &[Module], report: bool) -> bool {
        let mut changed = false;
        for (mi, m) in modules.iter().enumerate() {
            for (di, d) in m.decls.iter().enumerate() {
                if self.is_dup(mi, di) {
                    continue;
                }
                if matches!(d, Decl::Const { .. }) {
                    changed |=
                        if report { self.report_const(arena, mi, d) } else { self.step_const(arena, mi, d, false) };
                }
            }
        }
        changed
    }

    pub(super) fn step_const(&mut self, arena: &Arena, mi: usize, d: &Decl, report: bool) -> bool {
        let Decl::Const { name, ty, value, span, .. } = d else { return false };
        if let Some(te @ TypeExpr::Array { .. }) = ty {
            return self.step_const_array(arena, mi, name, te, *value, *span, report);
        }
        let prev_d = self.diags.items.len();
        let target = ty.as_ref().map(|t| self.resolve_type_impl(arena, mi, t, *span, None, report));
        if let Some((cv, inf_ty, exact, uf)) = self.eval_const_as(arena, mi, *value, report, target, None) {
            let has_ty = target.is_some();
            let cty = target.unwrap_or(inf_ty);
            if cty == self.types.error {
                return false;
            }
            if self.const_disallowed_ty(cty) {
                if report {
                    self.diags.error(
                        "E116",
                        *span,
                        format!("constant '{name}' must have a scalar, str, or fieldless enum type"),
                    );
                }
                return false;
            }
            if has_ty && report {
                self.check_const_target(&format!("constant '{name}'"), cv, inf_ty, exact, uf, cty, *span);
            }
            let raw = if !has_ty && let Some(ex) = exact {
                ex.raw()
            } else {
                match self.cast_const(cv, cty) {
                    ConstVal::Float(f) => f.to_bits(),
                    ConstVal::Int(v) => v as u64,
                    ConstVal::Str(i) => u64::from(i),
                }
            };
            let entry = (cty, raw, name.starts_with('_'));
            let (ex_val, is_uf) = ((!has_ty).then_some(exact).flatten(), !has_ty && uf);
            let changed = self.consts[mi].get(name) != Some(&entry)
                || self.const_untyped[mi].get(name).copied() != ex_val
                || self.const_untyped_float[mi].contains(name) != is_uf;
            if changed {
                self.consts[mi].insert(name.clone(), entry);
                if let Some(ex) = ex_val {
                    self.const_untyped[mi].insert(name.clone(), ex);
                } else {
                    self.const_untyped[mi].remove(name);
                }
                if is_uf {
                    self.const_untyped_float[mi].insert(name.clone());
                } else {
                    self.const_untyped_float[mi].remove(name);
                }
            }
            return changed;
        } else if report && self.diags.items.len() == prev_d {
            let msg = if matches!(arena.get_expr(*value).0, Expr::ArrayLit(_)) {
                format!("const array '{name}' requires explicit type T[N] or T[_]")
            } else {
                format!("cannot evaluate constant '{name}' at compile time")
            };
            self.diags.error("E124", *span, msg);
        }
        false
    }

    pub(super) fn const_disallowed_ty(&self, ty: TyId) -> bool {
        if ty == NO_TY {
            return true;
        }
        !match *self.types.get(ty) {
            Ty::Int { .. } | Ty::Float { .. } | Ty::Bool | Ty::Str => true,
            Ty::Enum(e) => !self.types.enums[e.0 as usize].is_tagged,
            _ => false,
        }
    }

    fn const_val_of(&self, ct: TyId, raw: u64) -> ConstVal {
        if ct == self.types.str_ {
            ConstVal::Str(raw as u32)
        } else if self.types.is_float(ct) {
            ConstVal::Float(f64::from_bits(raw))
        } else if self.types.is_signed(ct) {
            ConstVal::Int((raw as i64) as i128)
        } else {
            ConstVal::Int(raw as i128)
        }
    }

    pub(super) fn cast_const(&self, cv: ConstVal, ty: TyId) -> ConstVal {
        use ConstVal::{Float, Int, Str};
        if matches!(cv, Str(_)) {
            return cv;
        }
        match *self.types.get(ty) {
            Ty::Bool => Int(i128::from(match cv {
                Int(v) => v != 0,
                Float(v) => v != 0.0,
                Str(_) => true,
            })),
            Ty::Float { bits: 32 } => Float(f64::from(match cv {
                Int(v) => v as f32,
                Float(v) => v as f32,
                Str(_) => 0.0,
            })),
            Ty::Float { .. } => Float(match cv {
                Int(v) => v as f64,
                Float(v) => v,
                Str(_) => 0.0,
            }),
            Ty::Int { bits, signed } => {
                // Runtime float casts saturate to 64 bits before narrowing.
                let v = match cv {
                    Int(v) => v,
                    Float(f) if signed => f as i64 as i128,
                    Float(f) => f as u64 as i128,
                    Str(_) => 0,
                };
                let shift = 128 - bits;
                Int(if signed { v << shift >> shift } else { v & ((1i128 << bits) - 1) })
            }
            _ => cv,
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn check_const_target(
        &mut self,
        label: &str,
        cv: ConstVal,
        inf_ty: TyId,
        exact: Option<ExactInt>,
        uf: bool,
        cty: TyId,
        span: Span,
    ) -> bool {
        let mis = |s: &Self| {
            format!("{label} type mismatch: expected '{}', got '{}'", s.types.display(cty), s.types.display(inf_ty))
        };
        match *self.types.get(cty) {
            Ty::Int { bits, signed } => {
                if matches!(cv, ConstVal::Float(_)) || !self.types.is_int(inf_ty) {
                    self.diags.error("E116", span, mis(self));
                    return false;
                }
                if let Some(ex) = exact {
                    if !ex.fits(bits, signed) {
                        self.diags.error(
                            "E116",
                            span,
                            format!("{label} value {} out of range for '{}'", ex.disp(), self.types.display(cty)),
                        );
                        return false;
                    }
                } else if !self.types.can_widen(inf_ty, cty) {
                    self.diags.error("E116", span, mis(self));
                    return false;
                }
            }
            Ty::Float { bits } if exact.is_some_and(|e| e.fits_float(bits == 32)) => {}
            Ty::Float { .. } if !matches!(cv, ConstVal::Float(_)) || (!uf && !self.types.can_widen(inf_ty, cty)) => {
                self.diags.error("E116", span, mis(self));
                return false;
            }
            Ty::Bool if inf_ty != self.types.bool_ => {
                self.diags.error("E116", span, mis(self));
                return false;
            }
            Ty::Str if inf_ty != self.types.str_ => {
                self.diags.error("E116", span, mis(self));
                return false;
            }
            Ty::Enum(_) if inf_ty != cty => {
                self.diags.error("E116", span, mis(self));
                return false;
            }
            _ => {}
        }
        true
    }

    fn exact_fits_ty(&self, ex: ExactInt, ty: TyId) -> bool {
        matches!(*self.types.get(ty), Ty::Int { bits, signed } if ex.fits(bits, signed))
    }

    pub(super) fn resolve_exact_int(
        &mut self,
        ctx: &FnCtx,
        ex: ExactInt,
        def_ty: TyId,
        exp: (Option<TyId>, u8),
        span: Span,
        label: &str,
    ) -> TyId {
        let (exp_in, mode) = exp;
        if let Some(et) = exp_in
            && let Ty::Int { bits, signed } = *self.types.get(et)
        {
            if ex.fits(bits, signed) {
                return et;
            }
            if mode & MODE_CMP != 0 {
                if self.types.can_widen(et, def_ty) && self.exact_fits_ty(ex, def_ty) {
                    return def_ty;
                }
                if signed && ex.fits(64, true) {
                    return self.types.i64_;
                }
            }
            if ctx.report {
                self.diags.error(
                    "E116",
                    span,
                    format!("integer constant '{label}' ({}) out of range for '{}'", ex.disp(), self.types.display(et)),
                );
            }
            return et;
        }
        if ctx.report && !self.exact_fits_ty(ex, def_ty) {
            self.diags.error(
                "E116",
                span,
                format!("integer constant '{label}' ({}) out of range for '{}'", ex.disp(), self.types.display(def_ty)),
            );
        }
        def_ty
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn check_const_ref(
        &mut self,
        ctx: &FnCtx,
        id: ExprId,
        tmi: usize,
        name: &str,
        ct: TyId,
        cv: u64,
        exp: (Option<TyId>, u8),
        span: Span,
    ) -> TyId {
        self.check_privacy(ctx.module, tmi, name, span, ctx.report);
        if self.const_untyped_float[tmi].contains(name) {
            let ty = exp.0.filter(|&t| self.types.is_float(t)).unwrap_or(self.types.f64_);
            if ctx.report {
                self.expr_res.insert(id, ExprRes::FloatConst(f64::from_bits(cv)));
            }
            return ty;
        }
        if let Some(&ex) = self.const_untyped[tmi].get(name) {
            if let Some(ty) = exp.0.filter(|&t| self.types.is_float(t)) {
                return self.float_integer(ctx, id, ex, ty, span);
            }
            let ty = self.resolve_exact_int(ctx, ex, ct, exp, span, name);
            if ctx.report {
                self.expr_res.insert(id, ExprRes::Const(ex.raw()));
            }
            return ty;
        }
        if ctx.report {
            let r = self.const_res(ct, cv);
            self.expr_res.insert(id, r);
        }
        ct
    }
}
