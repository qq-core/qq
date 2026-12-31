use super::*;
use crate::check::consts::ExactInt;

const FLOAT_PATTERN_ERROR: &str =
    "match patterns do not support float values. Use 'if value == other:' to compare floats";

impl Checker<'_> {
    fn accepts_string_pattern(&self, ty: TyId) -> bool {
        matches!(*self.types.get(ty), Ty::Str | Ty::Bytes)
            || matches!(*self.types.get(ty), Ty::Slice { inner, .. } | Ty::Array { inner, .. } if inner == self.types.u8_)
    }

    // Only a plain constant can stand in for a missing variant. A leading dot
    // or payload binding is always an explicit variant pattern.
    fn pattern_const(&mut self, ctx: &FnCtx, st: TyId, name: &str, span: Span) -> bool {
        let (ty, raw, mi, key) = if let Some((prefix, nm)) = name.split_once('.') {
            let Some(mi) = self.lookup_member_mod(ctx.module, prefix, nm) else { return false };
            let Some(&(ty, raw, _)) = self.consts[mi].get(nm) else { return false };
            if !self.check_privacy(ctx.module, mi, nm, span, ctx.report) {
                return true;
            }
            (ty, raw, mi, nm)
        } else {
            match self.lookup_const_val(ctx.module, name, span, ctx.report) {
                Ok(Some((ty, raw, mi))) => (ty, raw, mi, name),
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
        } else if self.types.is_int(st) && self.types.is_int(ty) {
            let value = self.const_untyped[mi].get(key).copied().unwrap_or_else(|| {
                if self.types.is_signed(ty) { ExactInt::from_i64(raw as i64, false) } else { ExactInt::u64(raw) }
            });
            self.resolve_exact_int(ctx, value, ty, (Some(st), 0), span, name);
        } else if ty == self.types.str_ {
            if !self.accepts_string_pattern(st) {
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
        } else if ty != self.types.error && (ty != self.types.bool_ || st != self.types.bool_) {
            self.diags.error("E116", span, format!("constant '{name}' cannot match '{}'", self.types.display(st)));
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
                    self.check_pattern(ctx, scrut_ty, p, ps.span(i), bind && (i == 0 || optional_variant));
                }
                if ctx.report
                    && self.diags.items.len() == before
                    && let Ty::Enum(eid) = *self.types.get(scrut_ty)
                {
                    let en = &self.types.enums[eid.0 as usize];
                    if let Some(i) = ps.windows(2).position(|w| !same_bindings(&w[0], &w[1], en)) {
                        self.diags.error(
                            "E116",
                            ps.span(i + 1),
                            "match alternatives must bind the same names with the same types",
                        );
                    } else if ps.first().is_some_and(pat_binds) && let Some(i) = conflicting_fields(ps, en) {
                        self.diags.error("E116", ps.span(i), "a repeated variant must bind each name to the same field");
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
                if !ctx.report || scrut_ty == self.types.error {
                    return;
                }
                if self.types.is_float(scrut_ty) {
                    self.diags.error("E116", span, FLOAT_PATTERN_ERROR);
                } else if let Ty::Enum(eid) = *self.types.get(scrut_ty) {
                    if matches!(pat, Pattern::Str(_)) || self.types.enums[eid.0 as usize].is_tagged {
                        self.diags.error("E116", span, "literal pattern cannot match this enum");
                    }
                } else if matches!(pat, Pattern::Str(_)) {
                    if !self.accepts_string_pattern(scrut_ty) {
                        self.diags.error("E116", span, "string pattern requires str, bytes, or a byte array or slice");
                    }
                } else if !self.types.is_int(scrut_ty) {
                    self.diags.error("E116", span, "integer pattern requires integer or byte scrutinee");
                } else if let Pattern::Int(v) = *pat {
                    self.check_int_lit_range(v.unsigned_abs() as u64, v < 0, scrut_ty, span);
                } else if let Pattern::Char(c) = *pat {
                    self.check_int_lit_range(u64::from(c), false, scrut_ty, span);
                }
            }
            Pattern::Wild => {}
        }
    }
}

// The tag alone selects which fields to bind and which to close.
fn conflicting_fields(ps: &[Pattern], en: &EnumInfo) -> Option<usize> {
    let mut seen = fx::FxMap::default();
    ps.iter().position(|p| {
        let Pattern::Variant { name, binds, .. } = p else { return false };
        let Some(tag) = en.variant_index(name) else { return false };
        seen.insert(tag, binds).is_some_and(|prior| prior != binds)
    })
}
