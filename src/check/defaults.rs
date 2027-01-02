use super::collect::Checker;
use super::fx::*;
use super::sigs::fmt_type_expr;
use super::*;

pub(super) fn extract_param_defaults(f: &FnDecl) -> Vec<Option<ExprId>> {
    if f.params.iter().any(|p| p.default.is_some()) {
        f.params.iter().map(|p| p.default).collect()
    } else {
        Vec::new()
    }
}

// The template has no resolved names yet. The concrete pass checks each name.
pub(super) fn type_parts(arena: &Arena, id: ExprId, leaf: &mut impl FnMut(ExprId) -> bool) -> bool {
    match arena.get_expr(id).0 {
        Expr::Deref(inner) => type_parts(arena, *inner, leaf),
        Expr::StructLit { ty: Some(TypeExpr::Tuple(marker)), fields } if marker.is_empty() && fields.len() > 1 =>
            fields.iter().all(|f| type_parts(arena, f.value, leaf)),
        _ => leaf(id),
    }
}

fn default_record(arena: &Arena, id: ExprId) -> Option<(Option<&TypeExpr>, &[LitField])> {
    match arena.get_expr(id).0 {
        Expr::StructLit { ty: ty @ (None | Some(TypeExpr::Named(_) | TypeExpr::Qual(..))), fields } =>
            Some((ty.as_ref(), fields)),
        _ => None,
    }
}

fn default_parts(
    arena: &Arena, id: ExprId,
    leaf: &mut impl FnMut(ExprId) -> bool, inferred: &mut impl FnMut(ExprId),
) -> bool {
    let Some((written, fields)) = default_record(arena, id) else { return leaf(id) };
    if written.is_none() { inferred(id); }
    fields.iter().all(|f| default_parts(arena, f.value, leaf, inferred))
}

// Reject executable defaults even when the template is never instantiated.
fn const_template(arena: &Arena, id: ExprId) -> bool {
    match arena.get_expr(id).0 {
        Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::None
        | Expr::DotIdent(_) | Expr::Ident(_) => true,
        Expr::Field { base, name } if super::reflect::is_any_type_prop(name)
            && matches!(arena.get_expr(*base).0, Expr::Deref(_) | Expr::StructLit { .. }) =>
            type_parts(arena, *base, &mut |part| match arena.get_expr(part).0 {
                Expr::Ident(_) => true,
                Expr::Field { base, .. } | Expr::GenericRef { base, .. } => const_template(arena, *base),
                _ => false,
            }),
        Expr::Unary { inner, .. } | Expr::Cast { inner, .. } | Expr::Field { base: inner, .. }
        | Expr::GenericRef { base: inner, .. } => const_template(arena, *inner),
        Expr::Binary { lhs, rhs, .. } => const_template(arena, *lhs) && const_template(arena, *rhs),
        Expr::Call { callee, args, .. } if args.len() == 1 => {
            matches!(arena.get_expr(*callee).0, Expr::Ident(n) if n == "sizeof" || n == "alignof")
        }
        _ => false,
    }
}

impl Checker<'_> {
    fn default_receiver_params<'a>(&'a self, mi: usize, f: &'a FnDecl) -> &'a [String] {
        if !f.recv_type_params.is_empty() { return &f.recv_type_params; }
        let Some(recv) = &f.recv else { return &[] };
        self.generic_structs[mi].get(recv).map(|g| g.type_params.as_slice())
            .or_else(|| self.generic_enums[mi].get(recv).map(|g| g.type_params.as_slice()))
            .unwrap_or_default()
    }

    // Concrete field types are available even when the function is generic.
    fn template_records(
        &mut self, arena: &Arena, (mi, f): (usize, &FnDecl), id: ExprId,
        declared: Option<&TypeExpr>, expected: TyId,
    ) -> bool {
        let Some((written, fields)) = default_record(arena, id) else { return true };
        let mut source = written.or(declared);
        while let Some(TypeExpr::Opt(inner)) = source { source = Some(inner); }
        let expected = self.types.unwrap_opts(expected);
        if written.is_none() {
            // Applied generic records are excluded from constant defaults even after specialization.
            let applied_record = matches!(self.types.get(expected), Ty::Struct(sid)
                if self.types.structs[sid.0 as usize].generic_origin.is_some());
            if matches!(source, Some(TypeExpr::Tuple(_) | TypeExpr::Generic { .. }))
                || self.tuple_sid(expected).is_some() || applied_record { return false; }
        }
        if !fields.iter().any(|lf| default_record(arena, lf.value).is_some()) { return true; }
        let ty = match source {
            Some(TypeExpr::Named(n)) if f.type_params.contains(n) || self.default_receiver_params(mi, f).contains(n) => self.types.error,
            Some(te @ (TypeExpr::Named(_) | TypeExpr::Qual(..))) =>
                self.resolve_type_impl(arena, mi, te, arena.get_expr(id).1, None, false),
            Some(_) => self.types.error,
            None => expected,
        };
        let sid = self.types.source_record(ty).and_then(|(sid, ptr)| (!ptr).then_some(sid));
        fields.iter().enumerate().all(|(i, lf)| {
            let ft = sid.and_then(|sid| {
                let rec = &self.types.structs[sid.0 as usize];
                let slot = lf.name.as_deref().map_or(Some(i), |n| rec.field_index(n))?;
                rec.fields.get(slot).map(|field| field.ty)
            }).unwrap_or(self.types.error);
            self.template_records(arena, (mi, f), lf.value, None, ft)
        })
    }

    fn template_default(&mut self, arena: &Arena, mi: usize, f: &FnDecl, p: &Param, id: ExprId) -> bool {
        if let Expr::ArrayLit(items) = arena.get_expr(id).0 { return items.is_empty(); }
        default_parts(arena, id, &mut |e| const_template(arena, e), &mut |_| {})
            && self.template_records(arena, (mi, f), id, Some(&p.ty), self.types.error)
    }

    pub(super) fn validate_fn_decl_defaults(&mut self, arena: &Arena, mi: usize, f: &FnDecl) {
        let Some(first) = f.params.iter().position(|p| p.default.is_some()) else { return };
        let template = !f.type_params.is_empty() || !self.default_receiver_params(mi, f).is_empty();
        for p in &f.params[first..] {
            if let Some(id) = p.default {
                if template && !self.template_default(arena, mi, f, p, id) {
                    self.diags.error("E108", arena.get_expr(id).1, "default parameter value must be a compile-time constant");
                }
            } else {
                self.diags.error(
                    "E108",
                    p.span,
                    format!("parameter '{}' without default cannot follow parameter with default", p.name),
                );
            }
        }
    }

    fn record_default_type(&mut self, ty: TyId) -> bool {
        let mut work = Vec::new();
        let mut seen = FxSet::default();
        let mut pending = Some(self.types.unwrap_opts(ty));
        while let Some(current) = pending {
            let Some((sid, false)) = self.types.source_record(current) else { return false };
            let si = &self.types.structs[sid.0 as usize];
            if si.opaque || si.generic_origin.is_some() { return false; }
            for f in &si.fields {
                let inner = self.types.unwrap_opts(f.ty);
                if self.const_disallowed_ty(inner) && seen.insert(inner) {
                    work.push(inner);
                }
            }
            pending = work.pop();
        }
        !self.has_close(ty)
    }

    // A default can be checked without any call or function body using it.
    fn validate_default_record(&mut self, arena: &Arena, id: ExprId) {
        let (Expr::StructLit { fields, .. }, span) = arena.get_expr(id) else { return };
        self.validation_struct(id, fields, span, true);
        for field in fields {
            self.validate_default_record(arena, field.value);
        }
    }

    pub(super) fn check_fn_defaults(&mut self, arena: &Arena, fi: usize, report: bool) {
        let (fid, mi) = (self.fns[fi].id, self.fns[fi].module);
        let n = self.fns[fi].defaults.len();
        let mut dctx = FnCtx::default();
        dctx.reset(None, mi, None, report);
        if let Some(s) = self.fn_type_subst.get(&fid) {
            dctx.type_subst.clone_from(s);
        }
        let mut inferred = Vec::new();
        let mut variants = Vec::new();
        for pi in 0..n {
            let Some(def_id) = self.fns[fi].defaults[pi] else { continue };
            let pt = self.fns[fi].params[pi].1;
            let sp = arena.get_expr(def_id).1;
            dctx.used_effects = Effects::EMPTY;
            inferred.clear();
            variants.clear();
            let constant = match arena.get_expr(def_id).0 {
                Expr::ArrayLit(items) => items.is_empty()
                    && matches!(self.types.get(self.types.unwrap_opts(pt)), Ty::Bytes | Ty::Slice { .. }),
                Expr::StructLit { .. } => self.record_default_type(pt)
                    && default_parts(
                        arena, def_id, &mut |e| self.is_const_default_expr(arena, &dctx, e, &mut variants),
                        &mut |e| inferred.push(e),
                    ),
                _ => self.is_const_default_expr(arena, &dctx, def_id, &mut variants),
            };
            // Check inferred records and shorthand variants using the resolved expression types.
            let before = self.diags.items.len();
            let dt = constant.then(|| self.check_expr(arena, &mut dctx, def_id, Some(pt)));
            let Some(dt) = dt.filter(|_| {
                inferred.iter().all(|e| {
                    let ty = self.expr_ty[e.0 as usize];
                    ty == NO_TY || self.tuple_sid(ty).is_none()
                }) && variants.iter().all(|&e| self.resolved_default_variant(arena, e))
            }) else {
                if report {
                    self.diags.items.truncate(before);
                    self.diags.error("E108", sp, "default parameter value must be a compile-time constant");
                }
                continue;
            };
            let null_ptr_default = matches!(arena.get_expr(def_id).0, Expr::Cast { inner, .. }
                if matches!(arena.get_expr(*inner).0, Expr::Int(0)))
                && matches!(self.types.get(pt), Ty::Ptr { .. })
                && (self.fns[fi].declared_effects.0 & Effects::MEM.0 != 0);
            let mut enforced = dctx.used_effects.0 & Effects::ENFORCED.0;
            if null_ptr_default { enforced &= !Effects::MEM.0; }
            if report && enforced != 0 {
                self.diags.error("E108", sp, "default parameter value must be a compile-time constant");
            } else {
                self.check_compat_expr(arena, &dctx, def_id, dt, pt, sp);
                if report && self.diags.items.len() == before {
                    self.validate_default_record(arena, def_id);
                }
            }
        }
    }

    pub(super) fn check_fn_pos_arity(&mut self, fid: FnId, want: usize, got: usize, span: Span) {
        if got == want { return; }
        let s = &self.fns[fid.0 as usize];
        if got < want && (got..want).all(|i| s.default_of(i).is_some()) { return; }
        let label = self.clean_fn_label(fid.0 as usize);
        let min_req = (0..want).filter(|&i| s.default_of(i).is_none()).count();
        let msg = if got < want && min_req < want {
            format!("'{label}' expects at least {min_req} argument(s), got {got}")
        } else {
            format!("'{label}' expects {want} argument(s), got {got}")
        };
        self.diags.error("E111", span, msg);
    }

    pub(super) fn check_missing_fn_args(&mut self, fid: FnId, used: &[bool], span: Span) {
        let s = &self.fns[fid.0 as usize];
        let mut label = None;
        for (i, &u) in used.iter().enumerate() {
            if !u && s.default_of(i).is_none() {
                let pname = super::FnSig::param_name(&s.params[i].0);
                let label = label.get_or_insert_with(|| self.clean_fn_label(fid.0 as usize));
                self.diags.error("E111", span, format!("missing required argument '{pname}' in call to '{label}'"));
            }
        }
    }

    // A named constant array may supply its shape without being a by-value default.
    fn const_shape_value(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, variants: &mut Vec<ExprId>) -> bool {
        self.is_const_default_expr(arena, ctx, id, variants) || self.is_const_array_expr(arena, ctx, id)
    }

    fn is_const_default_expr(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, variants: &mut Vec<ExprId>) -> bool {
        let mi = ctx.module;
        match arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::None => true,
            Expr::Unary { op: UnOp::Neg | UnOp::Not | UnOp::BitNot, inner } => {
                self.is_const_default_expr(arena, ctx, *inner, variants)
            }
            Expr::Binary { lhs, rhs, .. } => {
                self.is_const_default_expr(arena, ctx, *lhs, variants)
                    && self.is_const_default_expr(arena, ctx, *rhs, variants)
            }
            Expr::Cast { inner, .. } => self.is_const_default_expr(arena, ctx, *inner, variants),
            Expr::Ident(n) => self.consts[mi].contains_key(n)
                || matches!(self.find_imported_mod_ro(mi, n, Self::has_const), Ok(Some(_))),
            Expr::DotIdent(_) => {
                variants.push(id);
                true
            }
            Expr::Field { base, name } => self.is_const_default_field(arena, ctx, *base, name, variants),
            Expr::Call { callee, args, .. } if args.len() == 1 => {
                matches!(arena.get_expr(*callee).0, Expr::Ident(n) if n == "sizeof" || n == "alignof")
                    && (self.is_const_type_node(arena, mi, args[0].value, &ctx.type_subst)
                        || self.const_shape_value(arena, ctx, args[0].value, variants))
            }
            _ => false,
        }
    }

    pub(super) fn is_const_type_node(&self, arena: &Arena, mi: usize, id: ExprId, subst: &FxMap<String, TyId>) -> bool {
        type_parts(arena, id, &mut |part| match arena.get_expr(part).0 {
            Expr::Ident(n) => {
                subst.contains_key(n)
                    || self.types.scalar_by_name(n).is_some()
                    || self.has_type(mi, n)
                    || matches!(self.find_imported_mod_ro(mi, n, Self::has_type), Ok(Some(_)))
                    || self.resolve_prelude_mod(mi, n, Self::has_type).is_some()
            }
            Expr::Field { base, name } => {
                matches!(arena.get_expr(*base).0, Expr::Ident(m) if self.lookup_member_mod(mi, m, name).is_some_and(|tmi| self.has_type(tmi, name)))
            }
            Expr::GenericRef { base, .. } => match arena.get_expr(*base).0 {
                Expr::Ident(n) => {
                    self.has_generic_type(mi, n)
                        || !matches!(self.find_imported_mod_ro(mi, n, Self::has_generic_type), Ok(None))
                        || self.resolve_prelude_mod(mi, n, Self::has_generic_type).is_some()
                }
                Expr::Field { base: mb, name } => {
                    matches!(arena.get_expr(*mb).0, Expr::Ident(m) if self.lookup_member_mod(mi, m, name).is_some_and(|tmi| self.has_generic_type(tmi, name)))
                }
                _ => false,
            },
            _ => false,
        })
    }

    fn resolved_default_variant(&self, arena: &Arena, id: ExprId) -> bool {
        let Expr::DotIdent(name) = arena.get_expr(id).0 else { return false };
        let ty = self.expr_ty[id.0 as usize];
        ty != NO_TY && matches!(*self.types.get(ty), Ty::Enum(eid) if self.enum_unit_variant(eid, name))
    }

    fn enum_unit_variant(&self, eid: EnumId, name: &str) -> bool {
        self.types.enums[eid.0 as usize]
            .variant_index(name)
            .is_some_and(|vi| self.types.enums[eid.0 as usize].variants[vi].fields.is_empty())
    }

    fn is_const_default_field(&self, arena: &Arena, ctx: &FnCtx, base: ExprId, name: &str, variants: &mut Vec<ExprId>) -> bool {
        let mi = ctx.module;
        if super::reflect::is_any_type_prop(name) && self.is_const_type_node(arena, mi, base, &ctx.type_subst) {
            return true;
        }
        if matches!(name, "len" | "size" | "align" | "has_close") && self.const_shape_value(arena, ctx, base, variants) {
            return true;
        }
        match arena.get_expr(base).0 {
            Expr::Ident(bn) => {
                if let Some(&eid) = self.enum_map[mi].get(bn) && self.enum_unit_variant(eid, name) {
                    return true;
                }
                if let Ok(Some(tmi)) = self.find_imported_mod_ro(mi, bn, Self::has_enum)
                    && let Some(&eid) = self.enum_map[tmi].get(bn)
                    && self.enum_unit_variant(eid, name)
                {
                    return true;
                }
                self.lookup_member_mod(mi, bn, name).is_some_and(|tmi| self.consts[tmi].contains_key(name))
            }
            Expr::Field { base: mb, name: en } => {
                let Expr::Ident(m) = arena.get_expr(*mb).0 else { return false };
                let Some(tmi) = self.lookup_member_mod(mi, m, en) else { return false };
                self.enum_map[tmi].get(en).is_some_and(|&eid| self.enum_unit_variant(eid, name))
            }
            Expr::GenericRef { base: gb, .. } => {
                let target = match arena.get_expr(*gb).0 {
                    Expr::Ident(en) => self.generic_enums[mi].get(en).or_else(|| {
                        self.find_imported_mod_ro(mi, en, Self::has_generic_enum)
                            .ok()
                            .flatten()
                            .and_then(|tmi| self.generic_enums[tmi].get(en))
                    }),
                    Expr::Field { base: mb, name: en } => match arena.get_expr(*mb).0 {
                        Expr::Ident(m) => self.lookup_member_mod(mi, m, en).and_then(|tmi| self.generic_enums[tmi].get(en)),
                        _ => None,
                    },
                    _ => None,
                };
                target.is_some_and(|ge| ge.variants.iter().any(|v| v.name == name && v.fields.is_empty()))
            }
            _ => false,
        }
    }
}

pub(super) fn fmt_default_expr(arena: &Arena, id: ExprId, sm: Option<&SourceMap>) -> String {
    let sp = arena.get_expr(id).1;
    if let Some(sm) = sm
        && let Some(f) = sm.files.get(sp.file.0 as usize)
        && let Some(txt) = f.src.get(sp.start as usize..(sp.end as usize).min(f.src.len()))
    {
        let t = txt.trim();
        if !t.is_empty() { return t.to_string(); }
    }
    fmt_const_expr_ast(arena, id)
}

// Match signature display in qq. Preserve valid UTF-8, escape other bytes individually.
pub(super) fn fmt_literal(bytes: &[u8], quote: char, short_nul: bool) -> String {
    const HEX: &[u8] = b"0123456789abcdef";
    debug_assert!(matches!(quote, '"' | '\''));
    if bytes.is_empty() { return if quote == '"' { "\"\"" } else { "''" }.into(); }
    let text = std::str::from_utf8(bytes).ok();
    if let Some(text) = text && !bytes.iter().any(|&b| b < 32 || b == 127 || b == b'\\' || b == quote as u8) {
        let mut s = String::with_capacity(bytes.len() + 2);
        s.push(quote);
        s.push_str(text);
        s.push(quote);
        return s;
    }
    let quote = quote as u8;
    let mut s = Vec::with_capacity(bytes.len() * 2 + 2);
    s.push(quote);
    for &b in bytes {
        match b {
            b'\0' if short_nul => s.extend_from_slice(b"\\0"),
            b'\n' => s.extend_from_slice(b"\\n"),
            b'\r' => s.extend_from_slice(b"\\r"),
            b'\t' => s.extend_from_slice(b"\\t"),
            c if c == quote || c == b'\\' => s.extend_from_slice(&[b'\\', c]),
            b' '..=b'~' => s.push(b),
            128.. if text.is_some() => s.push(b),
            _ => s.extend_from_slice(&[b'\\', b'x', HEX[(b >> 4) as usize], HEX[(b & 15) as usize]]),
        }
    }
    s.push(quote);
    String::from_utf8(s).unwrap()
}

pub(super) fn fmt_const_expr_ast(arena: &Arena, id: ExprId) -> String {
    let operand = |e| {
        let v = fmt_const_expr_ast(arena, e);
        if matches!(arena.get_expr(e).0, Expr::Binary { .. }) { format!("({v})") } else { v }
    };
    match arena.get_expr(id).0 {
        Expr::Int(v) => v.to_string(),
        Expr::Float(f) => format!("{f:?}"),
        Expr::Bool(b) => if *b { "true" } else { "false" }.into(),
        Expr::Char(c) => fmt_literal(&[*c], '\'', false),
        Expr::Str(bs) => fmt_literal(bs, '"', false),
        Expr::None => "none".into(),
        Expr::Ident(n) => n.clone(),
        Expr::DotIdent(n) => format!(".{n}"),
        Expr::Field { base, name } => {
            let b = fmt_const_expr_ast(arena, *base);
            if matches!(arena.get_expr(*base).0, Expr::Deref(_)) { format!("({b}).{name}") } else { format!("{b}.{name}") }
        }
        Expr::Deref(inner) => format!("*{}", operand(*inner)),
        Expr::StructLit { ty: Some(TypeExpr::Tuple(marker)), fields } if marker.is_empty() && fields.len() > 1 => {
            let args = fields.iter().map(|f| fmt_const_expr_ast(arena, f.value)).collect::<Vec<_>>().join(", ");
            format!("({args})")
        }
        Expr::StructLit { ty, fields } => {
            let args = fields.iter().map(|f| {
                let value = operand(f.value);
                if let Some(name) = &f.name { format!("{name}={value}") } else { value }
            }).collect::<Vec<_>>().join(", ");
            let prefix = ty.as_ref().map_or_else(|| ".".into(), |ty| fmt_type_expr(arena, ty));
            format!("{prefix}{{{args}}}")
        }
        Expr::GenericRef { base, type_args } => {
            let args = type_args.iter().map(|t| fmt_type_expr(arena, t)).collect::<Vec<_>>().join(", ");
            format!("{}<{args}>", fmt_const_expr_ast(arena, *base))
        }
        Expr::Unary { op, inner } => {
            let p = match op { UnOp::Neg => "-", UnOp::Not => "!", UnOp::BitNot => "~" };
            let arg = operand(*inner);
            if p == "-" && arg.starts_with('-') { format!("-({arg})") } else { format!("{p}{arg}") }
        }
        Expr::Binary { op, lhs, rhs } => {
            let o = match op {
                BinOp::Add => "+", BinOp::Sub => "-", BinOp::Mul => "*", BinOp::Div => "/", BinOp::Rem => "%",
                BinOp::And => "&", BinOp::Or => "|", BinOp::Xor => "^", BinOp::Shl => "<<", BinOp::Shr => ">>",
                BinOp::Eq => "==", BinOp::Ne => "!=", BinOp::Lt => "<", BinOp::Le => "<=", BinOp::Gt => ">",
                BinOp::Ge => ">=", BinOp::LogAnd => "&&", BinOp::LogOr => "||",
            };
            format!("{} {o} {}", operand(*lhs), operand(*rhs))
        }
        Expr::Cast { ty, inner } => format!("({} as {})", operand(*inner), fmt_type_expr(arena, ty)),
        Expr::Call { callee, args, .. } => {
            let a = args.iter().map(|x| fmt_const_expr_ast(arena, x.value)).collect::<Vec<_>>().join(", ");
            format!("{}({a})", fmt_const_expr_ast(arena, *callee))
        }
        _ => "...".into(),
    }
}
