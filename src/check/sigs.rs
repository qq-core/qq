mod const_value;
mod json;

use super::{collect::Checker, *};
use std::borrow::Cow;

#[derive(Debug, Clone, Default)]
pub struct SigsOpts { pub only_modules: Option<Vec<usize>>, pub only_pub: bool, pub layout: bool, pub lines: bool }

impl Checked {
    pub fn format_sigs(&self) -> String { self.format_sigs_opts(&SigsOpts::default(), None) }

    pub fn format_sigs_opts(&self, opts: &SigsOpts, sm: Option<&SourceMap>) -> String {
        let mut out = String::new();
        for (mi, m) in self.program.modules.iter().enumerate() {
            if !show_mod(opts, mi) { continue; }
            out.push_str(&format!("{}.qq\n", m.name));
            for (imp, items) in declared_reexports(m) {
                out.push_str("pub import ");
                out.push_str(&super::defaults::fmt_literal(imp.path.as_bytes(), '"'));
                out.push_str(": ");
                for (i, (name, _)) in items.iter().enumerate() {
                    if i != 0 { out.push_str(", "); }
                    out.push_str(name);
                }
                if let Some(line) = source_line(opts, sm, imp.span) { out.push_str(&format!(":{line}")); }
                out.push('\n');
            }
            for d in &m.decls {
                if let Some(line) = self.fmt_decl_sig(mi, d, opts, sm) {
                    push_line_prefix(&mut out, opts, sm, decl_span(d)); out.push_str(&line); out.push('\n');
                }
            }
            for f in &self.fns {
                if self.show_fn(mi, f, opts) {
                    push_line_prefix(&mut out, opts, sm, f.span);
                    out.push_str(&self.fmt_fn_sig(f, sm, f.effective_effects()));
                    out.push('\n');
                }
            }
            for d in &m.decls {
                if let Decl::Fn(fd) = d && self.show_generic_fn(mi, fd, opts) {
                    push_line_prefix(&mut out, opts, sm, fd.span);
                    out.push_str(&fmt_generic_fn(fd, &self.program.arena, sm, opts.layout)); out.push('\n');
                }
            }
        }
        out
    }

    fn show_fn(&self, mi: usize, f: &FnSig, opts: &SigsOpts) -> bool {
        f.module == mi && !f.is_test && !f.is_private && !f.name.contains('$')
            && f.recv.is_none_or(|sid| {
                let name = &self.types.structs[sid.0 as usize].name;
                !name.contains('$') && show_member(opts, name)
            })
    }

    fn receiver_params<'a>(&'a self, mi: usize, fd: &'a FnDecl) -> &'a [String] {
        self.program.modules[mi].receiver_params(fd)
    }

    fn show_generic_fn(&self, mi: usize, fd: &FnDecl, opts: &SigsOpts) -> bool {
        !fd.is_pkg && !fd.name.starts_with('_')
            && (!fd.type_params.is_empty() || !self.receiver_params(mi, fd).is_empty())
            && fd.recv.as_deref().is_none_or(|name| show_member(opts, name) && !self.program.modules[mi].pkg_item(name))
    }

    // The resolved type loses the spelling of aliases and re-exports at the field site.
    fn field_type(&self, declared: &TypeExpr, ty: TyId) -> String {
        fn member(name: &str) -> bool { !matches!(name, "len" | "size" | "align") }
        fn qualified_len(arena: &Arena, id: ExprId) -> bool {
            let visit = |e| qualified_len(arena, e);
            match arena.get_expr(id).0 {
                Expr::Field { name, base } => member(name) || visit(*base),
                Expr::Unary { inner, .. } | Expr::Cast { inner, .. } => visit(*inner),
                Expr::Binary { lhs, rhs, .. } => visit(*lhs) || visit(*rhs),
                Expr::Call { args, .. } => args.iter().any(|a| visit(a.value)),
                _ => false,
            }
        }
        fn qualified(arena: &Arena, t: &TypeExpr) -> bool {
            let visit = |t| qualified(arena, t);
            match t {
                TypeExpr::Qual(..) => true,
                TypeExpr::Generic { module, args, .. } => module.is_some() || args.iter().any(visit),
                TypeExpr::Array { inner, len } => visit(inner) || match len {
                    ArrayLen::Prop(_, name) => member(name),
                    ArrayLen::Expr(id) => qualified_len(arena, *id),
                    _ => false,
                },
                TypeExpr::Ptr { inner, .. } | TypeExpr::Slice { inner, .. } | TypeExpr::Opt(inner) => visit(inner),
                TypeExpr::FnPtr { params, ret, .. } | TypeExpr::Closure { params, ret, .. } =>
                    params.iter().any(visit) || ret.as_deref().is_some_and(visit),
                TypeExpr::Tuple(items) => items.iter().any(visit),
                TypeExpr::Named(_) | TypeExpr::Void => false,
            }
        }
        if qualified(&self.program.arena, declared) { fmt_type_expr(&self.program.arena, declared) } else { self.types.display(ty) }
    }

    fn error_label(&self, set: &ErrSet) -> String {
        error_label(&self.types, set)
    }

    fn fmt_decl_sig(&self, mi: usize, d: &Decl, opts: &SigsOpts, sm: Option<&SourceMap>) -> Option<String> {
        if !d.has_public_name() { return None; }
        match d {
            Decl::Const { name, .. } => {
                if let Some(&(ty, val, _)) = self.consts.get(&(mi, name.clone())) {
                    return Some(format!("const {name}:{}={}", self.types.display(ty), self.fmt_const_val(ty, val)));
                }
                let ca = self.const_arrays.iter().find(|c| c.module == mi && c.name == *name)?;
                Some(format!("const {name} {}", self.types.display(ca.ty)))
            }
            Decl::Global { name, .. } => {
                let g = self.globals.iter().find(|g| g.module == mi && g.name == *name)?;
                Some(format!("mut {name} {}", self.result_label(g.ty)))
            }
            Decl::ErrAlias { name, .. } => {
                let set = self.err_aliases.get(&(mi, name.clone()))?;
                Some(format!("type {name}={}", self.error_label(set)))
            }
            Decl::Enum { name, type_params, variants, non_exhaustive, .. } => {
                let attr = if *non_exhaustive { "@non_exhaustive " } else { "" };
                if !type_params.is_empty() {
                    let vs: Vec<_> = variants.iter().map(|v| fmt_ast_variant(&self.program.arena, v)).collect();
                    return Some(format!("{attr}enum {name}<{}>: {}", type_params.join(", "), vs.join(" ")));
                }
                let ei = self.types.enums.iter().find(|e| e.module == mi && e.name == *name && !e.name.contains('$'))?;
                let vs: Vec<_> = ei.variants.iter().map(|v| {
                    if v.fields.is_empty() { v.name.clone() } else {
                        let fs = fmt_names(v.fields.iter().map(|(n, t, _)| named(n, self.types.display(*t))), false, false);
                        format!("{}({})", v.name, fs)
                    }
                }).collect();
                Some(if ei.is_tagged && opts.layout { format!("{attr}enum {name}({}/{}): {}", ei.layout.size, ei.layout.align, vs.join(" ")) }
                    else { format!("{attr}enum {name}: {}", vs.join(" ")) })
            }
            Decl::Struct { name, type_params, packed, fields, .. } => {
                let pk = if *packed { "packed " } else { "" };
                if !type_params.is_empty() {
                    let fs = fmt_names(fields.iter().filter(|f| !opts.only_pub || f.is_public()).map(|f| Named {
                        is_pkg: f.is_pkg, readonly: f.readonly, ..named(&f.name, fmt_type_expr(&self.program.arena, &f.ty))
                    }), opts.layout, false);
                    return Some(format!("{pk}struct {name}<{}> {{{}}}", type_params.join(", "), fs));
                }
                let si = self.types.structs.iter().find(|s| s.module == mi && s.name == *name && !s.name.contains('$'))?;
                let fs = fmt_names(si.fields.iter().zip(fields).filter(|(_, d)| !opts.only_pub || d.is_public()).map(|(f, d)| Named {
                    is_pkg: d.is_pkg, readonly: d.readonly, offset: opts.layout.then_some(f.offset), ..named(&f.name, self.field_type(&d.ty, f.ty))
                }), opts.layout, false);
                Some(if opts.layout { format!("{pk}struct {name}({}/{}) {{{}}}", si.layout.size, si.layout.align, fs) }
                    else { format!("{pk}struct {name} {{{}}}", fs) })
            }
            Decl::Iface { name, .. } => {
                let ii = self.types.ifaces.iter().find(|i| i.module == mi && i.name == *name)?;
                let ms: Vec<_> = ii.methods.iter().map(|im| {
                    let ps = fmt_names(im.params.iter().map(|(n, t)| named(n, self.types.display(*t))), false, true);
                    let mut s = if im.ret == self.types.void { format!("{}({})", im.name, ps) }
                        else { format!("{}({}) {}", im.name, ps, grouped_result(self.types.display(im.ret))) };
                    if !im.effects.is_empty() { s.push_str(&format!(" uses {}", im.effects.format())); }
                    s
                }).collect();
                Some(format!("iface {name} {{{}}}", ms.join(", ")))
            }
            Decl::ExternFn { name, .. } => {
                let ex = self.externs.iter().find(|e| e.module == mi && e.name == *name)?;
                let ps = fmt_names(ex.params.iter().map(|(n, t)| named(n, self.types.display(*t))), false, true);
                let mut line = if ex.link_name != ex.name { format!("extern \"{}\" {name}({})", ex.link_name, ps) }
                    else { format!("extern {name}({})", ps) };
                if ex.ret != self.types.void { line.push_str(&format!(" {}", grouped_result(self.types.display(ex.ret)))); }
                if !ex.effects.is_empty() { line.push_str(&format!(" uses {}", ex.effects.format())); }
                append_contracts(&mut line, &self.program.arena, &ex.reqs, &ex.ens, sm);
                Some(line)
            }
            _ => None,
        }
    }

    pub(super) fn fmt_fn_sig(&self, f: &FnSig, sm: Option<&SourceMap>, eff: Effects) -> String {
        let ps = fmt_names(f.params.iter().enumerate().map(|(i, (n, t, uf))| Named {
            use_fields: *uf, default: f.default_of(i).map(|d| super::defaults::fmt_default_expr(&self.program.arena, d, sm)),
            ..named(FnSig::param_name(n), self.types.display(*t))
        }), false, true);
        let mut line = format!("{}({})", f.display_name(&self.types), ps);
        if f.ret != self.types.void { line.push(' '); line.push_str(&grouped_result(self.result_label(f.ret))); }
        if !f.errs.is_empty() {
            line.push('!'); line.push_str(&self.error_label(&f.errs));
        } else if f.fallible { line.push('!'); }
        if !eff.is_empty() { line.push_str(&format!(" uses {}", eff.format())); }
        if f.has_trust { line.push_str(if f.has_arena_trust { " [trust arena]" } else { " [trust]" }); }
        if sm.is_some() && let Some((_, _, reqs, ens, _)) = self.fn_bodies.iter().find(|b| b.0 == f.id) {
            append_contracts(&mut line, &self.program.arena, reqs, ens, sm);
        }
        line
    }
}

fn declared_reexports(m: &Module) -> impl Iterator<Item = (&ImportDecl, &[(String, Span)])> {
    m.imports.iter().filter_map(|imp| {
        if imp.reexport && let ImportItems::List(items) = &imp.items { Some((imp, items.as_slice())) }
        else { None }
    })
}

fn show_mod(opts: &SigsOpts, mi: usize) -> bool { opts.only_modules.as_ref().is_none_or(|ms| ms.contains(&mi)) }
fn show_member(opts: &SigsOpts, name: &str) -> bool { !opts.only_pub || !name.starts_with('_') }
#[derive(Default)]
struct Named<'a> {
    name: &'a str,
    ty: String,
    offset: Option<u64>,
    use_fields: bool,
    is_pkg: bool,
    readonly: bool,
    default: Option<String>,
}

fn named(name: &str, ty: String) -> Named<'_> { Named { name, ty, ..Default::default() } }

// Disambiguate a modified field from a field named `pkg` or `readonly`.
fn field_colon(p: &Named<'_>) -> bool {
    (p.is_pkg || p.readonly) && (crate::parser::is_upper_ident(p.name) || crate::types::is_scalar_type_name(p.name))
}

// An untyped name inherits the next explicit type. Only a trailing uint can stand alone.
fn fmt_names<'a>(items: impl Iterator<Item = Named<'a>>, keep_uint: bool, params: bool) -> String {
    let mut out = String::new();
    let mut items = items.peekable();
    let mut grouped_field = false;
    while let Some(p) = items.next() {
        // A bare effect name after a callback's `uses` extends its effect list.
        let keep = field_colon(&p) || !p.use_fields && p.default.is_none() && Effects::from_name(p.name).is_some()
            && out.rsplit(' ').find(|w| Effects::from_name(w).is_none()) == Some("uses");
        if !out.is_empty() { out.push_str(", "); }
        if p.use_fields { out.push_str("use "); }
        if !grouped_field {
            if p.is_pkg { out.push_str("pkg "); }
            if p.readonly { out.push_str("readonly "); }
        }
        out.push_str(p.name);
        if let Some(off) = p.offset { out.push_str(&format!("@{off}")); }
        let uint = matches!(&*p.ty, "uint" | "u64");
        let next = items.peek();
        let grouped = p.offset.is_none() && !p.use_fields && p.default.is_none()
            && next.is_some_and(|n| !n.use_fields && n.is_pkg == p.is_pkg && n.readonly == p.readonly && !field_colon(n) && n.ty == p.ty && (uint || n.default.is_none()));
        grouped_field = grouped && !keep;
        if keep || !grouped && (keep_uint || !uint || (next.is_some() && p.default.is_none())) {
            let bracket = p.offset.is_none() && p.ty.starts_with('[') && (!params || !p.ty.starts_with("[]"));
            if bracket || p.offset.is_none() && field_colon(&p) || params && p.name == "use" && !p.use_fields { out.push(':'); }
            out.push(' '); out.push_str(&p.ty);
        }
        if let Some(d) = p.default { out.push_str(" = "); out.push_str(&d); }
    }
    out
}

fn push_line_prefix(out: &mut String, opts: &SigsOpts, sm: Option<&SourceMap>, span: Span) {
    if let Some(line) = source_line(opts, sm, span) { out.push_str(&format!("L{line} ")); }
}

fn source_line(opts: &SigsOpts, sm: Option<&SourceMap>, span: Span) -> Option<usize> {
    if !opts.lines { return None; }
    let file = sm?.files.get(span.file.0 as usize)?;
    Some(file.line_col(span.start).0)
}

fn append_contracts(out: &mut String, arena: &Arena, reqs: &[ExprId], ens: &[ExprId], sm: Option<&SourceMap>) {
    let Some(sm) = sm else { return };
    for (kw, ids) in [("req", reqs), ("ens", ens)] {
        for &id in ids {
            let sp = arena.get_expr(id).1;
            let Some(f) = sm.files.get(sp.file.0 as usize) else { continue };
            let (mut s, mut e, b) = (sp.start as usize, (sp.end as usize).min(f.src.len()), f.src.as_bytes());
            while s > 0 && b[s - 1] == b'(' && f.src.get(s..e).is_some_and(|t| t.matches(')').count() > t.matches('(').count()) { s -= 1; }
            while e < b.len() && b[e] == b')' && f.src.get(s..e).is_some_and(|t| t.matches('(').count() > t.matches(')').count()) { e += 1; }
            if let Some(txt) = f.src.get(s..e) { out.push_str(&format!(" {kw} {}", txt.trim())); }
        }
    }
}

fn decl_span(d: &Decl) -> Span {
    match d {
        Decl::Const { span, .. } | Decl::Global { span, .. } | Decl::Struct { span, .. }
        | Decl::Enum { span, .. } | Decl::Iface { span, .. } | Decl::ErrAlias { span, .. }
        | Decl::ExternFn { span, .. } | Decl::Test { span, .. } => *span,
        Decl::Fn(f) => f.span,
    }
}

fn grouped_result(label: String) -> String {
    if !label.starts_with('(') && (label.contains("OwnedFn(") || label.contains("Fn(") && label.contains('!')) { format!("({label})") } else { label }
}
fn fmt_generic_fn(fd: &FnDecl, arena: &Arena, sm: Option<&SourceMap>, layout: bool) -> String {
    let mut head = String::new();
    if let Some(r) = &fd.recv {
        head.push_str(r);
        if !fd.recv_type_params.is_empty() { head.push_str(&format!("<{}>", fd.recv_type_params.join(", "))); }
        head.push('.');
    }
    head.push_str(&fd.name);
    if !fd.type_params.is_empty() { head.push_str(&format!("<{}>", fd.type_params.join(", "))); }
    let ps = fmt_names(fd.params.iter().map(|p| Named {
        use_fields: p.use_fields, default: p.default.map(|d| super::defaults::fmt_default_expr(arena, d, sm)),
        ..named(&p.name, fmt_type_expr(arena, &p.ty))
    }), layout, true);
    let mut line = format!("{head}({ps})");
    if let Some(ret) = &fd.ret { line.push(' '); line.push_str(&grouped_result(fmt_type_expr(arena, ret))); }
    if let Some(es) = &fd.err_set {
        line.push('!');
        push_err_set_expr(&mut line, arena, es);
    } else if fd.fallible { line.push('!'); }
    if !fd.effects.is_empty() { line.push_str(&format!(" uses {}", fd.effects.join(" "))); }
    let (ht, ha) = super::safety_util::stmts_trust_kind(arena, &fd.body);
    if ht { line.push_str(if ha { " [trust arena]" } else { " [trust]" }); }
    append_contracts(&mut line, arena, &fd.reqs, &fd.ens, sm);
    line
}

fn fmt_ast_variant(arena: &Arena, v: &EnumVariant) -> String {
    if v.fields.is_empty() { return v.name.clone(); }
    let fs = fmt_names(v.fields.iter().map(|f| named(&f.name, fmt_type_expr(arena, &f.ty))), false, false);
    format!("{}({})", v.name, fs)
}

fn fmt_callable_result(arena: &Arena, te: &TypeExpr, outer_suffix: bool) -> String {
    let label = fmt_type_expr(arena, te);
    let mut inner = te;
    while let TypeExpr::Ptr { inner: t, .. } | TypeExpr::Slice { inner: t, .. } | TypeExpr::Array { inner: t, .. } | TypeExpr::Opt(t) = inner {
        inner = t;
    }
    if matches!(inner, TypeExpr::Closure { fallible: true, .. } | TypeExpr::FnPtr { fallible: true, .. }
        | TypeExpr::Closure { err_set: Some(_), .. } | TypeExpr::FnPtr { err_set: Some(_), .. })
        || outer_suffix && matches!(inner, TypeExpr::Closure { .. } | TypeExpr::FnPtr { .. })
    {
        format!("({label})")
    } else { label }
}

fn push_err_set_expr(out: &mut String, arena: &Arena, set: &ErrSetExpr) {
    let mut payloads = set.payloads.iter().peekable();
    for (i, tag) in set.add.iter().enumerate() {
        if i > 0 { out.push('|'); }
        out.push_str(tag);
        if let Some((_, ty, _)) = payloads.next_if(|x| x.0 == i) {
            out.push('('); out.push_str(&fmt_type_expr(arena, ty)); out.push(')');
        }
    }
    for tag in &set.sub { out.push('-'); out.push_str(tag); }
}

pub(super) fn fmt_type_expr(arena: &Arena, te: &TypeExpr) -> String {
    match te {
        TypeExpr::Void => "void".into(), TypeExpr::Named(n) => n.clone(), TypeExpr::Qual(m, n) => format!("{m}.{n}"),
        TypeExpr::Generic { module, name, args } => {
            let a = args.iter().map(|t| fmt_type_expr(arena, t)).collect::<Vec<_>>().join(", ");
            module.as_ref().map_or_else(|| format!("{name}<{a}>"), |m| format!("{m}.{name}<{a}>"))
        }
        TypeExpr::Ptr { is_const, inner } => format!("{}*{}", if *is_const { "const " } else { "" }, fmt_type_expr(arena, inner)),
        TypeExpr::Slice { is_const, inner } => format!("{}[]{}", if *is_const { "const " } else { "" }, fmt_type_expr(arena, inner)),
        TypeExpr::Array { inner, len } => {
            let mut base = &**inner; while let TypeExpr::Array { inner, .. } = base { base = inner; }
            let n = match len { ArrayLen::Lit(n) => n.to_string(), ArrayLen::Const(c) => c.clone(), ArrayLen::Prop(t, p) => format!("{t}.{p}"), ArrayLen::Expr(e) => super::defaults::fmt_const_expr_ast(arena, *e) };
            if matches!(base, TypeExpr::Named(_) | TypeExpr::Qual(..) | TypeExpr::Generic { .. }) { format!("{}[{n}]", fmt_type_expr(arena, inner)) }
            else { format!("[{n}]{}", fmt_type_expr(arena, inner)) }
        }
        TypeExpr::Opt(i) => format!("?{}", fmt_type_expr(arena, i)),
        TypeExpr::FnPtr { params, ret, fallible, err_set }
        | TypeExpr::Closure { params, ret, fallible, err_set, .. } => {
            let ps = params.iter().map(|t| fmt_type_expr(arena, t)).collect::<Vec<_>>().join(", ");
            let kind = match te {
                TypeExpr::FnPtr { .. } => "fn",
                TypeExpr::Closure { owned: true, .. } => "OwnedFn",
                _ => "Fn",
            };
            let outer_suffix = *fallible
                || err_set.is_some()
                || matches!(te, TypeExpr::Closure { effects, .. } if !effects.is_empty());
            let mut s = ret.as_ref().map_or_else(|| format!("{kind}({ps})"),
                |r| format!("{kind}({ps}) {}", fmt_callable_result(arena, r, outer_suffix)));
            if *fallible || err_set.is_some() {
                s.push('!');
                if let Some(es) = err_set {
                    if es.add.is_empty() && es.sub.is_empty() { s.push_str("{}"); }
                    else { push_err_set_expr(&mut s, arena, es); }
                }
            }
            if let TypeExpr::Closure { effects, .. } = te && !effects.is_empty() { s.push_str(" uses "); s.push_str(&effects.join(" ")); }
            s
        }
        TypeExpr::Tuple(es) => format!("({})", es.iter().map(|t| fmt_type_expr(arena, t)).collect::<Vec<_>>().join(", ")),
    }
}

pub(super) fn emit_insert(sm: &SourceMap, diags: &mut DiagBag, code: &'static str, span: Span, msg: String, at: u32, insert: &str) {
    if let Some(f) = sm.files.get(span.file.0 as usize) && at > span.start && at <= span.end {
        let line = f.line_number(at);
        diags.error_fix(code, span, msg, crate::span::Fix { line, at: at as usize, old: String::new(), new: insert.into() });
    } else { diags.error(code, span, msg); }
}

fn error_label(types: &TypeArena, set: &ErrSet) -> String {
    set.iter().map(|tag| set.payload(tag).map_or_else(|| tag.clone(), |ty| format!("{tag}({})", types.display(ty)))).collect::<Vec<_>>().join("|")
}

fn propagation_conflict<'a>(actual: &'a ErrSet, known: &ErrSet, closed: bool, error_ty: TyId) -> Option<&'a str> {
    actual.iter().find(|tag| known.member(tag).map_or(closed, |(expected, _)| {
        let actual = actual.payload(tag);
        actual != expected && ![actual, expected].contains(&Some(error_ty))
    })).map(String::as_str)
}

impl Checker<'_> {
    pub(super) fn remember_callback_error_type(&mut self, id: ExprId, actual: TyId, expected: Option<TyId>) {
        let (fid, constraint) = match self.types.get(actual) {
            Ty::FnPtr { .. } | Ty::Closure { .. } => match self.expr_res.get(&id) {
                Some(ExprRes::FnVal(fid) | ExprRes::Closure { thunk: fid, .. }) => (*fid, Some(actual)),
                _ => return,
            },
            Ty::Struct(sid) => {
                let Some(fid) = self.types.owned_invoke(*sid) else { return };
                (fid, expected.filter(|&t| self.types.erased_signature(t).is_some()))
            }
            _ => return,
        };
        // The source function keeps inferred errors for callback adaptation.
        if let Some(ty) = constraint { self.erased.callback_error_types.insert(fid, ty); }
        else { self.erased.callback_error_types.remove(&fid); }
    }

    fn propagation_reason(&self, actual: &ErrSet, known: &ErrSet, closed: bool, reason: &'static str)
        -> Option<Cow<'static, str>> {
        let tag = propagation_conflict(actual, known, closed, self.types.error)?;
        if let Some((a, b)) = actual.payload(tag).zip(known.payload(tag))
            && self.types.display(a) == self.types.display(b)
            && let Some((a, b)) = self.qualified_payload_labels(a, b)
        {
            return Some(format!("{reason}. '{tag}({a})' conflicts with '{tag}({b})'").into());
        }
        Some(reason.into())
    }

    fn callback_propagation_refusal(&self, fid: FnId, actual: &ErrSet) -> Option<Cow<'static, str>> {
        let &ty = self.erased.callback_error_types.get(&fid)?;
        let contract = match self.types.get(ty) {
            Ty::FnPtr { errors, .. } | Ty::Closure { errors, .. } => errors.as_deref(),
            _ if self.types.erased_signature(ty).is_some() => self.types.erased_errors(ty),
            _ => return None,
        };
        match contract {
            None => Some("This callback cannot propagate errors".into()),
            Some(CallableErrors::Closed(set)) => {
                let reason = "The callback's error set does not cover every tag and payload type";
                if set.is_empty() { Some(reason.into()) } else { self.propagation_reason(actual, set, true, reason) }
            }
            _ => None,
        }
    }

    fn propagation_refusal(&self, fid: FnId, actual: &ErrSet) -> Option<Cow<'static, str>> {
        if let Some(reason) = self.callback_propagation_refusal(fid, actual) { return Some(reason); }
        let f = &self.fns[fid.0 as usize];
        let closed = f.errs_explicit.is_some();
        let known = f.errs_explicit.as_ref().unwrap_or(&f.errs);
        let reason = if closed { "The caller's declared error set does not cover every tag and payload type" }
            else { "This body uses the same error tag with an incompatible payload" };
        self.propagation_reason(actual, known, closed, reason)
    }

    pub(super) fn emit_e112(&mut self, expr: &Expr, span: Span, id: ExprId, ctx: &fx::FnCtx, caught: bool) {
        let Some(errs) = self.expr_err.get(&id) else { return };
        let reason = if caught { "Adding '?' would bypass the outer handler".into() }
            else if ctx.in_defer { "A 'defer' block cannot propagate errors".into() }
            else { ctx.fn_id.and_then(|fid| self.propagation_refusal(fid, errs)).unwrap_or_default() };
        let msg = if errs.is_empty() {
            if reason.is_empty() { "unhandled fallible expression (use '?' or 'catch')".into() } else { "unhandled error".into() }
        } else {
            let tags = error_label(&self.types, errs);
            if reason.is_empty() {
                format!("unhandled error(s) '{tags}': propagate with '?' or handle with 'catch'")
            } else { format!("unhandled error(s) '{tags}'") }
        };
        if !reason.is_empty() {
            self.diags.error("E112", span, format!("{msg}. Use 'catch' here. {reason}"));
        } else if matches!(expr, Expr::Call { .. }) && let Some(fix) = self.sm.files.get(span.file.0 as usize).and_then(|f| f.try_fix(span)) {
            self.diags.error_fix("E112", span, msg, fix);
        } else { self.diags.error("E112", span, msg); }
    }
}
