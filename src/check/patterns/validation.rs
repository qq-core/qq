use super::*;

const FLOAT_PATTERN_ERROR: &str =
    "match patterns do not support float values. Use 'if value == other:' to compare floats";

impl Checker<'_> {
    // Only a plain constant can stand in for a missing variant. A leading dot
    // or payload binding is always an explicit variant pattern.
    fn pattern_const(&mut self, ctx: &FnCtx, st: TyId, name: &str, span: Span) -> bool {
        let ty = if let Some((prefix, nm)) = name.split_once('.') {
            let Some(mi) = self.lookup_member_mod(ctx.module, prefix, nm) else { return false };
            let Some(&(ty, _, _)) = self.consts[mi].get(nm) else { return false };
            if !self.check_privacy(ctx.module, mi, nm, span, ctx.report) {
                return true;
            }
            ty
        } else {
            match self.lookup_const_val(ctx.module, name, span, ctx.report) {
                Ok(Some((ty, _, _))) => ty,
                Ok(None) => return false,
                Err(()) => return true, // Already diagnosed ambiguity.
            }
        };
        if let Ty::Enum(eid) = *self.types.get(st) {
            if self.types.enums[eid.0 as usize].is_tagged || (ty != st && !self.types.is_int(ty)) {
                self.diags.error("E116", span, format!("constant '{name}' cannot match this enum"));
            }
        } else if self.types.is_float(st) || self.types.is_float(ty) {
            self.diags.error("E116", span, FLOAT_PATTERN_ERROR);
        } else if ty == self.types.str_ {
            let ok = matches!(*self.types.get(st), Ty::Str | Ty::Bytes)
                || matches!(
                    *self.types.get(st),
                    Ty::Slice { inner: e, .. } | Ty::Array { inner: e, .. } if e == self.types.u8_
                );
            if !ok {
                self.diags.error(
                    "E116",
                    span,
                    format!("string constant '{name}' cannot match '{}'", self.types.display(st)),
                );
            }
        } else if matches!(*self.types.get(st), Ty::Str | Ty::Bytes) {
            self.diags.error(
                "E116",
                span,
                format!("non-string constant '{name}' cannot match '{}'", self.types.display(st)),
            );
        }
        true
    }

    pub(super) fn check_pattern(&mut self, ctx: &mut FnCtx, scrut_ty: TyId, pat: &Pattern, span: Span, bind: bool) {
        match pat {
            Pattern::Or(ps) => {
                let before = self.diags.items.len();
                let optional = self.types.is_opt(scrut_ty);
                let mut seen_optional = false;
                for (i, p) in ps.iter().enumerate() {
                    let optional_variant = optional && matches!(p, Pattern::Variant { binds, .. } if !binds.is_empty());
                    if optional_variant {
                        if seen_optional {
                            continue;
                        }
                        seen_optional = true;
                    }
                    self.check_pattern(ctx, scrut_ty, p, span, bind && (i == 0 || optional_variant));
                }
                if ctx.report
                    && self.diags.items.len() == before
                    && let Ty::Enum(eid) = *self.types.get(scrut_ty)
                {
                    let en = &self.types.enums[eid.0 as usize];
                    if ps.windows(2).any(|w| !same_bindings(&w[0], &w[1], en)) {
                        self.diags.error(
                            "E116",
                            span,
                            "match alternatives must bind the same names with the same types",
                        );
                    }
                }
            }
            Pattern::Variant { name, dot, binds } => {
                if let Ty::Enum(eid) = *self.types.get(scrut_ty) {
                    if let Some(vidx) = self.types.enums[eid.0 as usize].variant_index(name) {
                        let fields = &self.types.enums[eid.0 as usize].variants[vidx].fields;
                        let nf = fields.len();
                        if ctx.report && !binds.is_empty() && binds.len() != nf {
                            self.diags.error(
                                "E111",
                                span,
                                format!("variant '{name}' has {nf} field(s), pattern binds {}", binds.len()),
                            );
                        }
                        for (i, b) in binds.iter().enumerate() {
                            if b == "_" {
                                continue;
                            }
                            if ctx.report && binds[..i].contains(b) {
                                self.diags.error("E116", span, format!("duplicate pattern binding '{b}'"));
                            }
                            if bind {
                                ctx.define(b, fields.get(i).map_or(self.types.error, |f| f.1));
                            }
                        }
                    } else if ctx.report
                        && (*dot || !binds.is_empty() || !self.pattern_const(ctx, scrut_ty, name, span))
                    {
                        self.diags.error("E107", span, format!("unknown enum variant '{name}'"));
                    }
                } else if !binds.is_empty()
                    && let Ty::Opt(payload) = *self.types.get(scrut_ty)
                {
                    if ctx.report {
                        self.diags.error(
                            "E107",
                            span,
                            format!(
                                "cannot match optional '{}' with a variant pattern \
                            (use 'if value = optional:' and handle 'none' with 'else:')",
                                self.types.display(scrut_ty),
                            ),
                        );
                    }
                    // An optional has one payload regardless of the invalid variant name.
                    if bind {
                        let ty = if binds.len() == 1 { payload } else { self.types.error };
                        for b in binds.iter().filter(|b| *b != "_") {
                            ctx.define(b, ty);
                        }
                    }
                } else if ctx.report && scrut_ty != self.types.error {
                    let explicit_variant = *dot || !binds.is_empty();
                    if explicit_variant || !self.pattern_const(ctx, scrut_ty, name, span) {
                        let msg = if explicit_variant || name.contains('.') {
                            format!("variant pattern '{name}' cannot match '{}'", self.types.display(scrut_ty))
                        } else {
                            format!("unknown constant '{name}' in match pattern")
                        };
                        self.diags.error("E107", span, msg);
                    }
                }
            }
            Pattern::Range { .. } => {
                if ctx.report && scrut_ty != self.types.error && !self.types.is_int(scrut_ty) {
                    self.diags.error("E116", span, "range pattern requires integer or byte scrutinee");
                }
            }
            Pattern::Bool(_) => {
                if ctx.report && scrut_ty != self.types.error && scrut_ty != self.types.bool_ {
                    self.diags.error("E116", span, "boolean pattern requires bool scrutinee");
                }
            }
            Pattern::Int(_) | Pattern::Char(_) | Pattern::Str(_) => {
                if !ctx.report {
                    return;
                }
                if self.types.is_float(scrut_ty) {
                    self.diags.error("E116", span, FLOAT_PATTERN_ERROR);
                } else if let Ty::Enum(eid) = *self.types.get(scrut_ty)
                    && (matches!(pat, Pattern::Str(_)) || self.types.enums[eid.0 as usize].is_tagged)
                {
                    self.diags.error("E116", span, "literal pattern cannot match this enum");
                }
            }
            Pattern::Wild => {}
        }
    }
}
