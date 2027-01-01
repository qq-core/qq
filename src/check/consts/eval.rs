use super::*;
use crate::check::fx::FxMap;

fn const_truthy(value: ConstVal) -> Option<bool> {
    match value {
        ConstVal::Int(v) => Some(v != 0),
        ConstVal::Float(v) => Some(v != 0.0),
        ConstVal::Str(_) => None,
    }
}

impl Checker<'_> {
    pub(in crate::check) fn eval_const(
        &mut self,
        arena: &Arena,
        mi: usize,
        id: ExprId,
        report: bool,
    ) -> Option<EvalRes> {
        self.eval_const_as(arena, mi, id, report, None, None)
    }

    pub(in crate::check) fn eval_const_as(
        &mut self,
        arena: &Arena,
        mi: usize,
        id: ExprId,
        report: bool,
        expected: Option<TyId>,
        subst: Option<&FxMap<String, TyId>>,
    ) -> Option<EvalRes> {
        let float = expected.filter(|&t| self.types.is_float(t));
        let (e, span) = arena.get_expr(id);
        match e {
            Expr::Int(v) => Some((ConstVal::Int(*v as i128), self.types.u64_, Some(ExactInt::u64(*v)), false)),
            Expr::Float(f) => Some((ConstVal::Float(*f), self.types.f64_, None, true)),
            Expr::Bool(b) => Some((ConstVal::Int(i128::from(*b)), self.types.bool_, None, false)),
            Expr::Char(c) => Some((ConstVal::Int(*c as i128), self.types.u8_, None, false)),
            Expr::Str(b) => Some((ConstVal::Str(self.intern_const_str(b)), self.types.str_, None, false)),
            Expr::Ident(n) => {
                let (ct, raw, tmi) = self.lookup_const_val(mi, n, span, report).ok()??;
                Some(self.named_constant(tmi, n, ct, raw))
            }
            Expr::Field { base, name } => self.eval_const_field(arena, mi, *base, name, span, report, subst),
            Expr::Call { callee, type_args, args } if type_args.is_empty() && (args.len() == 1 || args.len() == 2) => {
                let (Expr::Ident(n), _) = arena.get_expr(*callee) else { return None };
                if args.len() == 1 && (n == "sizeof" || n == "alignof") && args[0].name.is_none() {
                    let ty = self
                        .eval_const_type(arena, mi, args[0].value, report, subst)
                        .filter(|&ty| ty != self.types.error && self.require_value_layout(ty, span, report))?;
                    let l = self.types.layout(ty);
                    return Some((
                        ConstVal::Int((if n == "sizeof" { l.size } else { l.align }) as i128),
                        self.types.u64_,
                        None,
                        false,
                    ));
                }
                if args.len() == 2 && n == "umulh" && args[0].name.is_none() && args[1].name.is_none() {
                    let (ConstVal::Int(a), at, ae, _) =
                        self.eval_const_as(arena, mi, args[0].value, report, None, subst)?
                    else {
                        return None;
                    };
                    let (ConstVal::Int(b), bt, be, _) =
                        self.eval_const_as(arena, mi, args[1].value, report, None, subst)?
                    else {
                        return None;
                    };
                    if self.types.is_int(at)
                        && !self.types.is_signed(at)
                        && self.types.is_int(bt)
                        && !self.types.is_signed(bt)
                    {
                        if ae.is_some_and(|e| e.ovf) || be.is_some_and(|e| e.ovf) {
                            return self.const_overflow(span, report, false);
                        }
                        let hi = ((u128::from(a as u64) * u128::from(b as u64)) >> 64) as u64;
                        return Some((ConstVal::Int(i128::from(hi)), self.types.u64_, None, false));
                    }
                }
                None
            }
            Expr::Cast { ty, inner } => {
                let (cv, it, ex, _) = self.eval_const_as(arena, mi, *inner, report, None, subst)?;
                let tt = self.resolve_type_impl(arena, mi, ty, span, subst, report);
                if tt == self.types.error {
                    return None;
                }
                // An explicit integer cast needs only the retained low bits.
                if !self.types.is_int(tt) && ex.is_some_and(|e| e.ovf) {
                    return self.const_overflow(span, report, false);
                }
                if matches!(cv, ConstVal::Str(_)) || tt == self.types.str_ {
                    if it == self.types.str_ && tt == self.types.str_ {
                        return Some((cv, tt, None, false));
                    }
                    if report {
                        self.diags.error("E116", span, "cannot cast to or from 'str' in constant expression");
                    }
                    return None;
                }
                if self.const_disallowed_ty(tt) {
                    if report {
                        self.diags.error("E116", span, "cannot cast to non-scalar type in constant expression");
                    }
                    return None;
                }
                if it != tt && matches!(self.types.get(tt), Ty::Enum(_)) {
                    if report {
                        self.diags.error("E116", span, "use a named enum variant in this constant expression");
                    }
                    return None;
                }
                Some((self.cast_const(cv, tt), tt, None, false))
            }
            Expr::Unary { op, inner } => {
                let (cv, ty, ex, uf) = self.eval_const_as(arena, mi, *inner, report, float, subst)?;
                if !self.check_const_unary(*op, ty, span, report) {
                    return None;
                }
                if *op != UnOp::Neg && ex.is_some_and(|e| e.ovf) {
                    return self.const_overflow(span, report, false);
                }
                if let (Some(t), UnOp::Neg, Some(e)) = (float, op, ex)
                    && e.fits_float(t == self.types.f32_)
                {
                    return Some((ConstVal::Float(-(e.to_i128() as f64)), t, None, false));
                }
                match (op, cv, ex) {
                    (UnOp::Neg, ConstVal::Int(_), Some(e)) => {
                        let ne = e.neg();
                        let nt = if ne.neg || e.mag == 0 { self.types.i64_ } else { self.types.u64_ };
                        Some((ConstVal::Int(ne.to_i128()), nt, Some(ne), false))
                    }
                    (UnOp::Neg, ConstVal::Int(v), None) => {
                        Some((self.cast_const(ConstVal::Int(v.wrapping_neg()), ty), ty, None, false))
                    }
                    (UnOp::Neg, ConstVal::Float(f), _) => {
                        Some((self.cast_const(ConstVal::Float(-f), ty), ty, None, uf))
                    }
                    (UnOp::BitNot, ConstVal::Int(v), _) => {
                        Some((self.cast_const(ConstVal::Int(!v), ty), ty, None, false))
                    }
                    (UnOp::Not, v, _) => {
                        Some((ConstVal::Int(i128::from(!const_truthy(v)?)), self.types.bool_, None, false))
                    }
                    _ => None,
                }
            }
            Expr::Binary { op, lhs, rhs } => {
                let logical = matches!(op, BinOp::LogAnd | BinOp::LogOr);
                let cmp = op.is_cmp();
                let hint = if cmp || logical { None } else { float };
                let left @ (lv, lt, le, _) = self.eval_const_as(arena, mi, *lhs, report, hint, subst)?;
                let right @ (rv, rt, re, _) = self.eval_const_as(arena, mi, *rhs, report, hint, subst)?;
                if matches!(lv, ConstVal::Str(_)) || matches!(rv, ConstVal::Str(_)) {
                    if let (ConstVal::Str(a), ConstVal::Str(b)) = (lv, rv)
                        && matches!(op, BinOp::Eq | BinOp::Ne)
                    {
                        return Some((
                            ConstVal::Int(i128::from((a == b) == (*op == BinOp::Eq))),
                            self.types.bool_,
                            None,
                            false,
                        ));
                    }
                    return None;
                }
                if !logical
                    && (self.types.is_float(lt) || self.types.is_float(rt)
                        || (hint.is_some() && le.is_some() && re.is_some()))
                {
                    return self.fold_float(arena, (*lhs, left), (*rhs, right), *op, hint, report);
                }
                let both_typed = le.is_none() && re.is_none();
                if !logical && !self.check_const_bin(*op, lt, rt, span, both_typed, report) {
                    return None;
                }
                let keeps_exact = le.is_some() && re.is_some() && !cmp && !logical;
                // An explicit cast can discard high bits of a left shift, but the count must be known.
                let need_inputs = !keeps_exact || matches!(op, BinOp::Div | BinOp::Rem | BinOp::Shr);
                if (need_inputs && le.is_some_and(|e| e.ovf))
                    || ((need_inputs || *op == BinOp::Shl) && re.is_some_and(|e| e.ovf))
                {
                    return self.const_overflow(span, report, cmp);
                }
                if logical {
                    let (a, b) = (const_truthy(lv)?, const_truthy(rv)?);
                    let value = if *op == BinOp::LogAnd { a && b } else { a || b };
                    return Some((ConstVal::Int(i128::from(value)), self.types.bool_, None, false));
                }
                if let (Some(a), Some(b)) = (le, re) {
                    return self.eval_exact_bin(*op, a, b, lt, rt);
                }
                let ty = if matches!(op, BinOp::Shl | BinOp::Shr) {
                    lt
                } else if le.is_some() {
                    rt
                } else if re.is_some() {
                    lt
                } else {
                    self.unify_ty(lt, rt)
                };
                self.eval_const_bin(*op, lv, rv, ty).map(|(v, t)| (v, t, None, false))
            }
            _ => None,
        }
    }

    fn const_overflow(&mut self, span: Span, report: bool, comparison: bool) -> Option<EvalRes> {
        if report {
            let msg = if comparison {
                "integer constant overflow in comparison"
            } else {
                "integer constant overflow in operand"
            };
            self.diags.error("E116", span, msg);
        }
        None
    }

    fn check_const_bin(&mut self, op: BinOp, lt: TyId, rt: TyId, span: Span, both_typed: bool, report: bool) -> bool {
        if op.is_cmp() {
            if lt == rt { return true; }
            if self.types.is_int(lt) && self.types.is_int(rt) {
                return !both_typed || self.check_cmp_signs(lt, rt, span, report);
            }
            if report { self.diags.error("E116", span, "comparison requires compatible scalar values"); }
            return false;
        }
        if self.types.is_int(lt) {
            if self.types.is_int(rt) { return true; }
            if matches!(op, BinOp::Shl | BinOp::Shr) {
                self.integer_rhs(lt, rt, span, report, "shift count");
                return false;
            }
        }
        if matches!(op, BinOp::And | BinOp::Or | BinOp::Xor) && lt == self.types.bool_ && rt == self.types.bool_ {
            return true;
        }
        if report { self.diags.error("E116", span, "arithmetic and bitwise operators require numeric operands"); }
        false
    }

    fn named_constant(&self, mi: usize, name: &str, ty: TyId, raw: u64) -> EvalRes {
        let exact = self.const_untyped[mi].get(name).copied();
        let cv = exact.map_or_else(|| self.const_val_of(ty, raw), |e| ConstVal::Int(e.to_i128()));
        (cv, ty, exact, self.const_untyped_float[mi].contains(name))
    }

    pub(in crate::check) fn const_type_name(
        &mut self, mi: usize, name: &str, span: Span, report: bool, subst: Option<&FxMap<String, TyId>>,
    ) -> Result<Option<TyId>, ()> {
        if let Some(ty) = crate::check::reflect::parse_rf_ty(name) { return Ok(Some(ty)); }
        if let Some(ty) = subst.and_then(|s| s.get(name)) { return Ok(Some(*ty)); }
        if self.declared_value(mi, name) { return Ok(None); }
        self.resolve_unqual_type(mi, name, span, report)
    }

    fn const_type_prefix<'a>(
        &mut self, arena: &'a Arena, mi: usize, base: ExprId, name: &str, (span, report): (Span, bool),
    ) -> Option<(usize, &'a str)> {
        let Expr::Ident(m) = arena.get_expr(base).0 else { return None };
        let tmi = self.lookup_member_mod(mi, m, name)?;
        if self.declared_value(mi, m) || !self.check_privacy(mi, tmi, name, span, report) { return None; }
        Some((tmi, m))
    }

    fn eval_const_type(
        &mut self,
        arena: &Arena,
        mi: usize,
        id: ExprId,
        report: bool,
        subst: Option<&FxMap<String, TyId>>,
    ) -> Option<TyId> {
        let (e, span) = arena.get_expr(id);
        match e {
            Expr::Ident(n) => self.const_type_name(mi, n, span, report, subst).ok().flatten(),
            Expr::Field { base, name } => {
                let (tmi, _) = self.const_type_prefix(arena, mi, *base, name, (span, report))?;
                self.resolve_local_type(tmi, name)
            }
            Expr::GenericRef { base, type_args } => {
                // A specialized function is a value even when it has an observable layout.
                if !self.is_const_type_node(arena, mi, id, subst.unwrap_or(&FxMap::default())) { return None; }
                if let Expr::Ident(n) = arena.get_expr(*base).0 && self.declared_value(mi, n) { return None; }
                let te = Self::generic_type_operand(arena, *base, type_args, |prefix, item| {
                    self.const_type_prefix(arena, mi, prefix, item, (span, report)).map(|(_, m)| m.to_owned())
                })?;
                Some(self.form_type(arena, mi, &te, span, subst, report))
            }
            _ => self
                .compound_type_node(arena, id, report, |ck, child| ck.eval_const_type(arena, mi, child, report, subst)),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn eval_const_field(
        &mut self,
        arena: &Arena,
        mi: usize,
        base: ExprId,
        name: &str,
        span: Span,
        report: bool,
        subst: Option<&FxMap<String, TyId>>,
    ) -> Option<EvalRes> {
        let site = if let Expr::Ident(n) = arena.get_expr(base).0
            && (crate::check::reflect::parse_rf_ty(n).is_some() || subst.is_some_and(|s| s.contains_key(n)))
        {
            crate::check::reflect::PropSite::Reflected
        } else {
            crate::check::reflect::PropSite::Const
        };
        if crate::check::reflect::is_any_type_prop(name)
            && let Some(ty) = self.eval_const_type(arena, mi, base, report, subst)
            && let Some((rty, cv)) = self.eval_type_prop(ty, name, site, (span, report)).ok()?
        {
            return Some((cv, rty, None, false));
        }
        if name == "len"
            && let Some((ConstVal::Str(idx), _, _, _)) = self.eval_const_as(arena, mi, base, false, None, subst)
        {
            return Some((ConstVal::Int(self.const_strs[idx as usize].len() as i128), self.types.u64_, None, false));
        }
        let (eid, idx) = match arena.get_expr(base).0 {
            Expr::Ident(bn) => {
                if name == "len" && let Some(len) = self.const_array_len(mi, bn).or_else(|| {
                    let owner = self.find_imported_mod_ro(mi, bn, Self::has_const_array).ok()??;
                    self.const_array_len(owner, bn)
                }) { return Some(len); }
                let eid_opt = self.enum_map[mi].get(bn).copied().or_else(|| {
                    let owner = self.resolve_imported_mod(mi, bn, span, report, Self::has_enum).ok()??;
                    self.enum_map[owner].get(bn).copied()
                });
                if let Some(eid) = eid_opt
                    && let Some(idx) = self.types.enums[eid.0 as usize].variant_index(name)
                {
                    (eid, idx)
                } else {
                    let tmi = self.lookup_member_mod(mi, bn, name)?;
                    let &(ct, raw, _) = self.consts[tmi].get(name)?;
                    if !self.check_privacy(mi, tmi, name, span, report) {
                        return None;
                    }
                    return Some(self.named_constant(tmi, name, ct, raw));
                }
            }
            Expr::Field { base: mb, name: en } => {
                let (Expr::Ident(m), _) = arena.get_expr(*mb) else { return None };
                let tmi = self.lookup_member_mod(mi, m, en)?;
                if !self.check_privacy(mi, tmi, en, span, report) {
                    return None;
                }
                if name == "len"
                    && let Some(v) = self.const_array_len(tmi, en)
                {
                    return Some(v);
                }
                let &eid = self.enum_map[tmi].get(en)?;
                let idx = self.types.enums[eid.0 as usize].variant_index(name)?;
                (eid, idx)
            }
            _ => return None,
        };
        let en = &self.types.enums[eid.0 as usize];
        if en.is_tagged {
            if report {
                self.diags.error(
                    "E116",
                    span,
                    format!("constant expressions require a fieldless enum, but '{}' has payload variants", en.name),
                );
            }
            return None;
        }
        // Constants determine layout before the method tables are populated.
        if self.modules[en.module].decls.iter().any(|d| matches!(d,
            Decl::Fn(f) if f.name == "close" && f.params.is_empty() && f.recv.as_ref() == Some(&en.name)
        )) {
            if report {
                let msg = format!("owning enum '{}' cannot be used in a constant expression because it has 'close()'", en.name);
                self.diags.error("E116", span, msg);
            }
            return None;
        }
        Some((ConstVal::Int(idx as i128), self.types.intern(Ty::Enum(eid)), None, false))
    }

    fn eval_exact_bin(&self, op: BinOp, a: ExactInt, b: ExactInt, lt: TyId, rt: TyId) -> Option<EvalRes> {
        if op.is_cmp() {
            let ord = ExactInt::cmp_ord(a, b);
            let r = match op {
                BinOp::Eq => ord.is_eq(),
                BinOp::Ne => ord.is_ne(),
                BinOp::Lt => ord.is_lt(),
                BinOp::Le => ord.is_le(),
                BinOp::Gt => ord.is_gt(),
                BinOp::Ge => ord.is_ge(),
                _ => false,
            };
            return Some((ConstVal::Int(i128::from(r)), self.types.bool_, None, false));
        }
        if matches!(op, BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Rem) {
            let ex = match op {
                BinOp::Add => ExactInt::add(a, b),
                BinOp::Sub => ExactInt::add(a, b.neg()),
                BinOp::Mul => ExactInt::mul(a, b),
                _ => ExactInt::div_rem(a, b, op == BinOp::Rem)?,
            };
            let ty = if !ex.neg && lt != self.types.i64_ && rt != self.types.i64_ {
                self.types.u64_
            } else {
                self.types.i64_
            };
            return Some((ConstVal::Int(ex.to_i128()), ty, Some(ex), false));
        }
        if !a.neg && !b.neg && !a.ovf && !b.ovf && lt != self.types.i64_ && rt != self.types.i64_ {
            let (x, y) = (a.mag, b.mag);
            let r = match op {
                BinOp::And => x & y,
                BinOp::Or => x | y,
                BinOp::Xor => x ^ y,
                BinOp::Shl => x.wrapping_shl((y as u32) & 63),
                BinOp::Shr => x.wrapping_shr((y as u32) & 63),
                _ => return None,
            };
            return Some((ConstVal::Int(i128::from(r)), self.types.u64_, Some(ExactInt::u64(r)), false));
        }
        let ex = match op {
            BinOp::And => ExactInt::from_i64((a.raw() & b.raw()) as i64, a.ovf || b.ovf),
            BinOp::Or => ExactInt::from_i64((a.raw() | b.raw()) as i64, a.ovf || b.ovf),
            BinOp::Xor => ExactInt::from_i64((a.raw() ^ b.raw()) as i64, a.ovf || b.ovf),
            BinOp::Shl => ExactInt::from_i64((a.raw() as i64).wrapping_shl((b.raw() as u32) & 63), a.ovf || b.ovf),
            BinOp::Shr => ExactInt::from_i64((a.raw() as i64).wrapping_shr((b.raw() as u32) & 63), a.ovf || b.ovf),
            _ => return None,
        };
        Some((ConstVal::Int(ex.to_i128()), self.types.i64_, Some(ex), false))
    }
}
