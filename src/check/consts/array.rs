use super::*;

impl Checker<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn step_const_array(
        &mut self,
        arena: &Arena,
        mi: usize,
        name: &str,
        te: &TypeExpr,
        value: ExprId,
        span: Span,
        report: bool,
    ) -> bool {
        if !report && self.const_array_map[mi].contains_key(name) {
            return false;
        }
        let TypeExpr::Array { inner, len } = te else { return false };
        let inner_ty = self.resolve_type_impl(arena, mi, inner, span, None, report);
        if inner_ty == self.types.error {
            return false;
        }
        let kind = match *self.types.get(inner_ty) {
            Ty::Bool => (0u8, 1u8),
            Ty::Int { bits, .. } => (1, bits),
            Ty::Float { bits } => (2, bits),
            _ => {
                if report {
                    self.diags.error(
                        "E116",
                        span,
                        format!("const array element type must be a scalar, got '{}'", self.types.display(inner_ty)),
                    );
                }
                return false;
            }
        };
        let (ve, vspan) = arena.get_expr(value);
        let Expr::ArrayLit(elems) = ve else {
            if report {
                self.diags.error("E124", vspan, format!("const array '{name}' initializer must be an array literal"));
            }
            return false;
        };
        let n = if matches!(len, ArrayLen::Const(cn) if cn == "_") {
            elems.len() as u64
        } else if let Some(n) = self.resolve_array_len(arena, mi, len, span, None, report) {
            n
        } else {
            return false;
        };
        if elems.len() as u64 != n {
            if report {
                self.diags.error(
                    "E116",
                    span,
                    format!("const array '{name}' length mismatch: expected {n}, got {}", elems.len()),
                );
            }
            return false;
        }
        let elay = self.types.layout(inner_ty);
        // Publish the length only after all dependencies resolve. Pack
        // element values once, with final sizes and alignments.
        let mut bytes = if report { Vec::with_capacity(elems.len() * elay.size as usize) } else { Vec::new() };
        for &el in elems {
            let (ee, esp) = arena.get_expr(el);
            if !report && matches!(ee, Expr::Int(_) | Expr::Bool(_) | Expr::Float(_) | Expr::Char(_)) {
                continue;
            }
            let ep = self.diags.items.len();
            let Some((cv, et, exact, uf)) = self.eval_const_as(arena, mi, el, report, Some(inner_ty), None) else {
                if report && self.diags.items.len() == ep {
                    self.diags.error("E124", esp, "const array element must be a compile-time constant");
                }
                return false;
            };
            if !report {
                continue;
            }
            if !self.check_const_target("const array element", cv, et, exact, uf, inner_ty, esp) {
                return false;
            }
            let cv = if kind.0 == 2 { self.cast_const(cv, inner_ty) } else { cv };
            if !self.pack_const_elem(&mut bytes, kind, inner_ty, cv, et, esp) {
                return false;
            }
        }
        let cty = self.types.array(inner_ty, n);
        let align = elay.align.max(1) as u32;
        if let Some(&idx) = self.const_array_map[mi].get(name) {
            let cur = &mut self.const_arrays[idx as usize];
            (cur.ty, cur.align, cur.bytes) = (cty, align, bytes);
            false
        } else {
            let idx = self.const_arrays.len() as u32;
            self.const_arrays.push(ConstArrayInfo {
                module: mi,
                name: name.to_string(),
                ty: cty,
                align,
                bytes,
                is_private: name.starts_with('_'),
            });
            self.const_array_map[mi].insert(name.to_string(), idx);
            true
        }
    }

    fn pack_const_elem(
        &mut self,
        bytes: &mut Vec<u8>,
        kind: (u8, u8),
        inner_ty: TyId,
        cv: ConstVal,
        et: TyId,
        sp: Span,
    ) -> bool {
        match (kind, cv) {
            ((0, _), ConstVal::Int(v)) if et == self.types.bool_ => bytes.push(u8::from(v != 0)),
            ((1, bits), ConstVal::Int(v)) if et != self.types.bool_ => match bits {
                8 => bytes.push(v as u8),
                16 => bytes.extend_from_slice(&(v as u16).to_le_bytes()),
                32 => bytes.extend_from_slice(&(v as u32).to_le_bytes()),
                _ => bytes.extend_from_slice(&(v as u64).to_le_bytes()),
            },
            ((2, bits), ConstVal::Float(f)) => match bits {
                32 => bytes.extend_from_slice(&(f as f32).to_le_bytes()),
                _ => bytes.extend_from_slice(&f.to_le_bytes()),
            },
            _ => {
                self.diags.error(
                    "E116",
                    sp,
                    format!("const array element type mismatch: expected '{}'", self.types.display(inner_ty)),
                );
                return false;
            }
        }
        true
    }

    pub(in crate::check) fn const_array_len(&self, mi: usize, name: &str) -> Option<EvalRes> {
        let &idx = self.const_array_map[mi].get(name)?;
        if let Ty::Array { len, .. } = *self.types.get(self.const_arrays[idx as usize].ty) {
            Some((ConstVal::Int(len as i128), self.types.u64_, None, false))
        } else {
            None
        }
    }
}
