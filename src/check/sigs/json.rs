use super::{SigsOpts, contracts, declared_reexports, fmt_type_expr, show_mod};
use crate::ast::{Arena, Decl, ExprId, FieldDecl, FnDecl, TypeExpr};
use crate::check::Checked;
use crate::span::{SourceMap, push_json_escaped};
use crate::types::ErrSet;
use std::collections::BTreeMap;

// Generic signatures keep alias names and the first declaration of each tag.
fn generic_errors(fd: &FnDecl) -> BTreeMap<&str, Option<&TypeExpr>> {
    let mut tags = BTreeMap::new();
    if let Some(es) = &fd.err_set {
        let mut payloads = es.payloads.iter().peekable();
        for (i, tag) in es.add.iter().enumerate() {
            let ty = payloads.next_if(|x| x.0 == i).map(|(_, te, _)| te);
            tags.entry(tag.as_str()).or_insert(ty);
        }
        for tag in &es.sub { tags.remove(tag.as_str()); }
    }
    tags
}

fn payloads<'a>(out: &mut Vec<String>, values: impl Iterator<Item = (&'a str, String)>) {
    let entries: Vec<_> = values.map(|(tag, ty)| json_kv(tag, &ty)).collect();
    if !entries.is_empty() { out.push(format!("\"err_payloads\":{{{}}}", entries.join(","))); }
}

impl Checked {
    fn error_types(&self, out: &mut Vec<String>, set: &ErrSet) {
        payloads(out, set.iter().filter_map(|t| Some((t.as_str(), self.types.display(set.payload(t)?)))));
    }

    pub fn format_sigs_json(&self) -> String { self.format_sigs_json_opts(&SigsOpts::default()) }

    pub fn format_sigs_json_opts(&self, opts: &SigsOpts) -> String {
    self.format_sigs_json_source(opts, None)
    }

    pub(crate) fn format_sigs_json_source(&self, opts: &SigsOpts, sm: Option<&SourceMap>) -> String {
        let mut out = String::from("{\"modules\":[");
        let default = |id| crate::check::defaults::fmt_default_expr(&self.program.arena, id, None);
        let mut first_mod = true;
        let mut trust = contracts::Trust::new(self);
        for (mi, m) in self.program.modules.iter().enumerate() {
            if !show_mod(opts, mi) { continue; }
            if !first_mod { out.push(','); }
            first_mod = false;
            let item = |span, name: &str, extra: &str| self.json_item(mi, name, extra, super::source_line(opts, sm, span));
            let (mut consts, mut globals, mut aliases, mut enums, mut structs, mut ifaces, mut externs, mut fns) =
                (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new());
            for d in &m.decls {
                if !d.has_public_name() { continue; }
                let span = super::decl_span(d);
                match d {
                    Decl::Const { name, .. } => {
                        if let Some(&(ty, val, _)) = self.consts.get(&(mi, name.clone())) {
                            consts.push(item(span, name, &format!("{},{}", json_kv("ty", &self.types.display(ty)), json_kv("val", &self.fmt_const_val(ty, val)))));
                        } else if let Some(ca) = self.const_arrays.iter().find(|c| c.module == mi && c.name == *name) {
                            consts.push(item(span, name, &json_kv("ty", &self.types.display(ca.ty))));
                        }
                    }
                    Decl::Global { name, .. } => {
                        if let Some(g) = self.globals.iter().find(|g| g.module == mi && g.name == *name) {
                            globals.push(item(span, name, &json_kv("ty", &self.result_label(g.ty))));
                        }
                    }
                    Decl::ErrAlias { name, .. } => {
                        if let Some(set) = self.err_aliases.get(&(mi, name.clone())) {
                            let mut parts = vec![format!("\"tags\":{}", json_str_arr(set.iter().map(String::as_str)))];
                            self.error_types(&mut parts, set);
                            aliases.push(item(span, name, &parts.join(",")));
                        }
                    }
                    Decl::Enum { name, type_params, variants, non_exhaustive, zero_valid, .. } => {
                        let vs = json_str_arr(variants.iter().map(|v| v.name.as_str()));
                        let mut parts = Vec::new();
                        if zero_valid.is_some() { parts.push("\"zero_valid\":true".to_string()); }
                        if *non_exhaustive { parts.push("\"non_exhaustive\":true".to_string()); }
                        if type_params.is_empty() {
                            let Some(ei) = self.types.enums.iter().find(|e| e.module == mi && e.name == *name) else { continue };
                            if ei.is_tagged { parts.push("\"tagged\":true".to_string()); }
                            if opts.layout { parts.push(format!("\"size\":{},\"align\":{}", ei.layout.size, ei.layout.align)); }
                        } else {
                            parts.push(format!("\"type_params\":{}", json_str_arr(type_params.iter().map(String::as_str))));
                        }
                        if !variants.is_empty() { parts.push(format!("\"variants\":{vs}")); }
                        let payloads: Vec<_> = variants.iter().filter(|v| !v.fields.is_empty()).map(|v| {
                            format!("{{{},\"fields\":[{}]}}", json_kv("name", &v.name), json_ast_fields(&self.program.arena, &v.fields, false, |_| false).join(","))
                        }).collect();
                        if !payloads.is_empty() { parts.push(format!("\"payloads\":[{}]", payloads.join(","))); }
                        enums.push(item(span, name, &parts.join(",")));
                    }
                    Decl::Struct { name, type_params, packed, fields, zero_valid, .. } => {
                        let mut parts = Vec::new();
                        if zero_valid.is_some() { parts.push("\"zero_valid\":true".to_string()); }
                        if *packed { parts.push("\"packed\":true".to_string()); }
                        let fs: Vec<_> = if type_params.is_empty() {
                            let Some(si) = self.types.structs.iter().find(|s| s.module == mi && s.name == *name) else { continue };
                            if opts.layout { parts.push(format!("\"size\":{},\"align\":{}", si.layout.size, si.layout.align)); }
                            json_fields(fields.iter().zip(&si.fields), opts.only_pub, |d, f| {
                                (self.field_type(&d.ty, f.ty), opts.layout.then_some(f.offset), opts.only_pub && self.private_type(f.ty))
                            })
                        } else {
                            parts.push(format!("\"type_params\":{}", json_str_arr(type_params.iter().map(String::as_str))));
                            json_ast_fields(&self.program.arena, fields, opts.only_pub, |f| {
                                opts.only_pub && self.private_template_type(mi, type_params, &f.ty)
                            })
                        };
                        if !fs.is_empty() { parts.push(format!("\"fields\":[{}]", fs.join(","))); }
                        structs.push(item(span, name, &parts.join(",")));
                    }
                    Decl::Iface { name, methods, .. } => {
                        if let Some(ii) = self.types.ifaces.iter().find(|i| i.module == mi && i.name == *name) {
                            let ms: Vec<_> = ii.methods.iter().zip(methods).map(|(im, method)| {
                                let ps: Vec<_> = im.params.iter().map(|(n, t)| json_param(n, &self.types.display(*t), false, None)).collect();
                                let mut mp = vec![json_kv("name", &im.name)];
                                push_fn_tail(&mut mp, &ps, &self.types.display(im.ret), None, im.effects.names(), (false, false));
                                if let Some(line) = super::source_line(opts, sm, method.span) {
                                    mp.push(format!("\"line\":{line}"));
                                }
                                format!("{{{}}}", mp.join(","))
                            }).collect();
                            let extra = if ms.is_empty() { String::new() } else { format!("\"methods\":[{}]", ms.join(",")) };
                            ifaces.push(item(span, name, &extra));
                        }
                    }
                    Decl::ExternFn { name, .. } => {
                        if let Some(ex) = self.externs.iter().find(|e| e.module == mi && e.name == *name) {
                            let ps: Vec<_> = ex.params.iter().map(|(n, t)| json_param(n, &self.types.display(*t), false, None)).collect();
                            let mut ep = vec![json_kv("link_name", &ex.link_name)];
                            push_fn_tail(&mut ep, &ps, &self.types.display(ex.ret), None, ex.effects.names(), (false, false));
                            push_contracts(&mut ep, &self.program.arena, &ex.reqs, &ex.ens, sm);
                            externs.push(item(span, name, &ep.join(",")));
                        }
                    }
                    Decl::Fn(fd) if self.show_generic_fn(mi, fd, opts) => {
                        let tps = self.receiver_params(mi, fd).iter().chain(&fd.type_params).map(String::as_str);
                        let ps: Vec<_> = fd.params.iter().map(|p| {
                            json_param(&p.name, &fmt_type_expr(&self.program.arena, &p.ty), p.use_fields, p.default.map(default))
                        }).collect();
                        let mut fp = vec![format!("\"type_params\":{}", json_str_arr(tps))];
                        let ret = fd.ret.as_ref().map_or_else(|| "void".into(), |t| fmt_type_expr(&self.program.arena, t));
                        let errs = generic_errors(fd);
                        let tags = fn_errors(errs.keys().copied(), fd.fallible, fd.err_set.is_some());
                        push_fn_tail(&mut fp, &ps, &ret, tags, fd.effects.iter().map(String::as_str), trust.decl(fd));
                        payloads(&mut fp, errs.into_iter().filter_map(|(tag, ty)| Some((tag, fmt_type_expr(&self.program.arena, ty?)))));
                        push_contracts(&mut fp, &self.program.arena, &fd.reqs, &fd.ens, sm);
                        let name = fd.recv.as_ref().map_or_else(|| fd.name.clone(), |r| format!("{r}.{}", fd.name));
                        fns.push((fd.span.start, item(fd.span, &name, &fp.join(","))));
                    }
                    _ => {}
                }
            }
            let decls = contracts::FnDecls::new(m);
            for f in &self.fns {
                if !self.show_fn(mi, f, opts) { continue; }
                let ps: Vec<_> = f.params.iter().enumerate().map(|(i, (n, t, uf))| {
                    json_param(super::FnSig::param_name(n), &self.types.display(*t), *uf, f.default_of(i).map(default))
                }).collect();
                let mut fp = Vec::new();
                let decl = decls.get(f.span);
                let effects = self.effect_names(f, f.effective_effects());
                push_fn_tail(
                    &mut fp, &ps, &self.result_label(f.ret),
                    fn_errors(f.errs.iter().map(String::as_str), f.fallible, f.errs_explicit.is_some()),
                    effects, trust.signature(f, decl),
                );
                self.error_types(&mut fp, &f.errs);
                if let Some(decl) = decl {
                    push_contracts(&mut fp, &self.program.arena, &decl.reqs, &decl.ens, sm);
                }
                fns.push((f.span.start, item(f.span, &f.display_name(&self.types), &fp.join(","))));
            }
            fns.sort_by_key(|(offset, _)| *offset);
            let fns = fns.into_iter().map(|(_, f)| f).collect();
            out.push_str(&format!("{{{}", json_kv("name", &m.name)));
            if let Some(path) = super::signature_path(opts, sm, m.file) {
                out.push(','); push_kv(&mut out, "file", path);
            }
            let reexports = declared_reexports(m).map(|(imp, items)| {
                let path = json_kv("path", &imp.path);
                let items = json_str_arr(items.iter().map(|(name, _)| name.as_str()));
                format!("{{{path},\"items\":{items}}}")
            }).collect();
            for (k, v) in [
                ("consts", consts), ("globals", globals), ("err_aliases", aliases),
                ("enums", enums), ("structs", structs), ("ifaces", ifaces), ("externs", externs), ("fns", fns),
                ("reexports", reexports),
            ] {
                if !v.is_empty() { out.push_str(&format!(",\"{k}\":[{}]", v.join(","))); }
            }
            out.push('}');
        }
        out.push_str("]}\n");
        out
    }

    fn json_item(&self, mi: usize, name: &str, extra: &str, line: Option<usize>) -> String {
        let mut out = String::with_capacity(12 + name.len() + extra.len());
        out.push('{');
        push_kv(&mut out, "name", name);
        if !extra.is_empty() { out.push(','); out.push_str(extra); }
        if !self.docs.is_empty() && let Some(doc) = self.docs.get(&(mi, name.to_string())) {
            out.push(',');
            push_kv(&mut out, "doc", doc.trim());
        }
        if let Some(line) = line {
            use std::fmt::Write;
            let _ = write!(out, ",\"line\":{line}");
        }
        out.push('}');
        out
    }
}

fn push_contracts(parts: &mut Vec<String>, arena: &Arena, reqs: &[ExprId], ens: &[ExprId], sm: Option<&SourceMap>) {
    let Some(sm) = sm else { return };
    for (key, mut texts) in contracts::clauses(arena, reqs, ens, sm) {
        if let Some(first) = texts.next() {
            let values = json_str_arr(std::iter::once(first).chain(texts));
            parts.push(format!("\"{key}\":{values}"));
        }
    }
}

fn json_str_arr(items: impl IntoIterator<Item = impl AsRef<str>>) -> String {
    let mut out = String::from("[");
    for (i, value) in items.into_iter().enumerate() {
        if i != 0 { out.push(','); }
        push_string(&mut out, value.as_ref());
    }
    out.push(']');
    out
}

fn push_string(out: &mut String, value: &str) {
    out.push('"');
    push_json_escaped(out, value);
    out.push('"');
}

fn push_kv(out: &mut String, key: &str, value: &str) {
    out.push('"');
    out.push_str(key);
    out.push_str("\":");
    push_string(out, value);
}

fn json_kv(k: &str, v: &str) -> String {
    let mut out = String::with_capacity(k.len() + v.len() + 5);
    push_kv(&mut out, k, v);
    out
}

fn json_ast_fields(arena: &Arena, fields: &[FieldDecl], only_pub: bool, hidden: impl Fn(&FieldDecl) -> bool) -> Vec<String> {
    json_fields(fields.iter().map(|f| (f, ())), only_pub, |f, ()| (fmt_type_expr(arena, &f.ty), None, hidden(f)))
}

fn json_fields<'a, T>(fields: impl IntoIterator<Item = (&'a FieldDecl, T)>, only_pub: bool,
    describe: impl Fn(&FieldDecl, T) -> (String, Option<u64>, bool)) -> Vec<String> {
    let mut omitted = false;
    fields.into_iter().enumerate().filter_map(|(i, (f, ty))| {
        if only_pub && !f.is_public() { omitted = true; return None; }
        let (ty, offset, hidden) = describe(f, ty);
        Some(json_field(f, &ty, offset, omitted.then_some(i), hidden))
    }).collect()
}

fn json_field(f: &FieldDecl, ty: &str, offset: Option<u64>, index: Option<usize>, hidden: bool) -> String {
    let scope = if f.is_pkg { ",\"pkg\":true" } else { "" };
    let readonly = if f.readonly { ",\"readonly\":true" } else { "" };
    let idx = index.map(|n| format!(",\"index\":{n}")).unwrap_or_default();
    let marker = if hidden { ",\"has_private_type\":true" } else { "" };
    let off = offset.map(|n| format!(",\"offset\":{n}")).unwrap_or_default();
    format!("{{{}{scope}{readonly}{idx}{marker}{off},{}}}", json_kv("name", &f.name), json_kv("ty", ty))
}

fn json_param(name: &str, ty: &str, uf: bool, default: Option<String>) -> String {
    let mut s = String::with_capacity(19 + name.len() + ty.len());
    s.push('{');
    push_kv(&mut s, "name", name);
    s.push(',');
    push_kv(&mut s, "ty", ty);
    if uf { s.push_str(",\"use\":true"); }
    if let Some(v) = default {
        s.push(',');
        push_kv(&mut s, "default", &v);
    }
    s.push('}');
    s
}

fn push_tail_list(p: &mut Vec<String>, key: &str, items: impl IntoIterator<Item = impl AsRef<str>>) {
    let mut items = items.into_iter().peekable();
    if items.peek().is_some() { p.push(format!("\"{key}\":{}", json_str_arr(items))); }
}

// A closed set can lose its last tag through subtraction. Calls still require handling.
fn fn_errors<'a>(tags: impl Iterator<Item = &'a str>, fallible: bool, explicit: bool) -> Option<String> {
    let mut tags = tags.peekable();
    if explicit || tags.peek().is_some() {
        Some(format!("\"errs\":{}", json_str_arr(tags)))
    } else {
        fallible.then(|| "\"errs\":[\"*\"]".into())
    }
}

fn push_fn_tail(
    p: &mut Vec<String>, ps: &[String], ret: &str, errs: Option<String>,
    effs: impl IntoIterator<Item = impl AsRef<str>>, trust: (bool, bool),
) {
    if !ps.is_empty() { p.push(format!("\"params\":[{}]", ps.join(","))); }
    p.push(json_kv("ret", ret));
    p.extend(errs);
    push_tail_list(p, "effects", effs);
    if trust.0 { p.push(if trust.1 { "\"trust\":true,\"arena\":true" } else { "\"trust\":true" }.into()); }
}
