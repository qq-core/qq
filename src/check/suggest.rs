// Scope-aware spelling suggestions are offered for review, never applied by --fix.
mod methods;
use methods::MethodUse;
use super::collect::Checker;
use super::fx::{FnCtx, ImplicitField, NO_TY};
use super::*;

fn sdk_segment(s: &str) -> bool {
    s.as_bytes().first().is_some_and(u8::is_ascii_alphabetic)
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

fn sdk_module_near(base: &std::path::Path, sub: &str) -> Option<String> {
    let (parent, leaf) = sub.rsplit_once('/').map_or((None, sub), |(p, l)| (Some(p), l));
    let leaf = leaf.strip_suffix(".qq").unwrap_or(leaf);
    if !sdk_segment(leaf) { return None; }

    let mut dir = base.to_path_buf();
    if let Some(parent) = parent {
        for part in parent.split('/') {
            if !sdk_segment(part) { return None; }
            dir.push(part);
            if !std::fs::symlink_metadata(&dir).ok()?.is_dir() { return None; }
        }
    }
    let mut choice = Choice::new(leaf);
    for entry in std::fs::read_dir(dir).ok()?.flatten() {
        let name = entry.file_name();
        if let Some(stem) = name.to_str().and_then(|s| s.strip_suffix(".qq"))
            && sdk_segment(stem) && entry.file_type().is_ok_and(|t| t.is_file())
        {
            choice.add(stem);
            if choice.ambiguous { return None; }
        }
    }
    let hit = choice.hit?;
    Some(match parent {
        Some(p) => format!("std/{p}/{hit}"),
        None => format!("std/{hit}"),
    })
}

fn near(a: &str, b: &str) -> bool {
    let (a, b) = (a.as_bytes(), b.as_bytes());
    if a.len() < 3 || a.len().abs_diff(b.len()) > 1 { return false; }
    let i = a.iter().zip(b).take_while(|(x, y)| x == y).count();
    if a.len() > b.len() { return a[i + 1..] == b[i..]; }
    if a.len() < b.len() { return a[i..] == b[i + 1..]; }
    i < a.len() && (a[i + 1..] == b[i + 1..] ||
        (i + 1 < a.len() && a[i] == b[i + 1] && a[i + 1] == b[i] && a[i + 2..] == b[i + 2..]))
}

#[derive(Default)]
struct Choice<'a> {
    want: &'a str,
    hit: Option<String>,
    ambiguous: bool,
}

impl<'a> Choice<'a> {
    fn new(want: &'a str) -> Self { Self { want, ..Self::default() } }

    fn needs_guide(&self) -> bool {
        (self.hit.is_none() || self.ambiguous) && !self.want.starts_with('_')
    }

    fn add(&mut self, s: &str) {
        if self.ambiguous || self.hit.as_deref() == Some(s) || !near(self.want, s) { return; }
        if self.hit.is_some() { self.ambiguous = true; }
        else { self.hit = Some(s.into()); }
    }

    fn report(self, c: &mut Checker<'_>, code: &'static str, span: Span, msg: String) {
        let Some(name) = c.written_name(span, self.want) else { return c.diags.error(code, span, msg) };
        if !self.ambiguous && let Some(hit) = self.hit {
            c.diags.suggest(code, name, msg, hit);
        } else { c.diags.error(code, name, msg); }
    }
}

pub(super) fn report_block_colon(bag: &mut crate::span::DiagBag, span: Span, prefix: &str, msg: &str) {
    let at = prefix.len();
    let sep = if at + 1 < span.start as usize || prefix.ends_with([' ', '\t']) { "" } else { " " };
    let fix = crate::span::Fix { line: 0, at, old: ":".into(), new: sep.into() };
    bag.error_fix("E017", Span::new(span.file, at, at + 1), msg, fix);
}

impl Checker<'_> {
    // A projection spans its receiver and selector. A generated name may have no source token.
    pub(super) fn written_name(&self, span: Span, name: &str) -> Option<Span> {
        let end = span.end as usize;
        let start = end.checked_sub(name.len())?;
        let src = &self.sm.files.get(span.file.0 as usize)?.src;
        (src.get(start..end) == Some(name)).then(|| Span::new(span.file, start, end))
    }

    // Import aliases and loader suffixes can differ from the SDK path.
    pub(super) fn std_source<'m>(&'m self, m: &'m Module) -> Option<&'m str> {
        if !m.is_std { return None; }
        let src = self.sm.files.get(m.file.0 as usize)?;
        let path = if let Some(label) = &src.sdk_name {
            label.strip_prefix("std/")?
        } else if let Some(path) = &src.path {
            path.file_name()?.to_str()?
        } else {
            return Some(m.name.strip_prefix("std_").unwrap_or(&m.name));
        };
        path.strip_suffix(".qq")
    }

    pub(super) fn std_name(&self, mi: usize) -> Option<&str> {
        let name = self.std_source(self.modules.get(mi)?)?;
        name.split('/').all(sdk_segment).then_some(name)
    }

    pub(super) fn std_hint(module: Option<&str>, msg: &mut String) {
        if let Some(name) = module { msg.push_str(&format!(" (see 'qq std {name}')")); }
    }

    pub(super) fn unknown_module(&self, path: &str) -> String {
        let mut msg = format!("unknown module '{path}'");
        let sub = path.strip_prefix("std/");
        if path == "std" || sub.is_some() {
            if let Some(hit) = sub.zip(self.sm.sdk_dir.as_deref()).and_then(|(sub, base)| sdk_module_near(base, sub)) {
                msg.push_str(&format!(" (try '{hit}')"));
            } else {
                msg.push_str(" (list modules with 'qq std')");
            }
        }
        msg
    }

    // A new qualifier can load a local peer before a transitive SDK import.
    fn str_prefix(&self, ctx: &FnCtx, name: &str) -> Option<&str> {
        let imports = &self.modules[ctx.module].imports;
        let mi = imports.iter().filter_map(|imp| imp.target).find(|&m| self.std_name(m) == Some("str"))?;
        let f = &self.fns[self.fn_map[mi].get(name)?.0 as usize];
        if f.is_private || f.params.first()?.1 != self.types.str_ { return None; }
        imports.iter().filter_map(|imp| imp.alias.as_deref()).chain(["str"]).find(|&prefix| {
            prefix != "self" && self.lookup_module(ctx.module, prefix) == Some(mi) && !self.is_value_ident(ctx, prefix)
        })
    }

    pub(super) fn scope_error(&mut self, span: Span) {
        self.diags.error("E116", span, "bare `{ ... }` is a struct literal. Use `if true { ... }` for a local scope");
    }

    pub(super) fn call_only_scope(&self, arena: &Arena, span: Span, fields: &[LitField]) -> bool {
        let Some(file) = self.sm.files.get(span.file.0 as usize) else { return false };
        !fields.is_empty() && fields.iter().all(|field| {
            let (Expr::Call { callee, .. }, call) = arena.get_expr(field.value) else { return false };
            if self.expr_ty[field.value.0 as usize] != self.types.void || call.file != span.file
                || matches!(arena.get_expr(*callee).0, Expr::Ident(name) if name == "with") { return false; }
            let end = call.end as usize;
            end > 0 && file.src.as_bytes().get(end - 1) == Some(&b')')
                && file.src.get(end..).is_some_and(Self::scope_call_tail)
        })
    }

    // A comma between fields would still be invalid between statements.
    fn scope_call_tail(mut tail: &str) -> bool {
        loop {
            tail = tail.trim_start_matches([' ', '\t', '\r', '\n', ')']);
            let Some(comment) = tail.strip_prefix("//") else { return !tail.is_empty() && !tail.starts_with(',') };
            let Some((_, rest)) = comment.split_once('\n') else { return false };
            tail = rest;
        }
    }

    pub(super) fn if_block_error(&mut self, arena: &Arena, id: ExprId, fields: &[LitField], stmt: bool) -> bool {
        let span = arena.get_expr(id).1;
        let is_body = |body: &[StmtId]| matches!(body,
            [s] if matches!(arena.get_stmt(*s).0, Stmt::Expr(e) if *e == id));
        if fields.is_empty() {
            if stmt && arena.stmts.iter().any(|(s, _)| matches!(s,
                Stmt::If { then_body, elifs, else_body, .. }
                    if is_body(then_body) || is_body(else_body) || elifs.iter().any(|(_, _, b)| is_body(b))
            )) {
                self.diags.error("E116", span,
                    "empty '{}' is a record literal here. Put a single '{}' directly after the condition or 'else'");
                return true;
            }
            return false;
        }
        // Void calls separated by statement boundaries cannot be record fields.
        let Some(f) = self.sm.files.get(span.file.0 as usize) else { return false };
        let open = span.start as usize;
        let Some(head) = f.src.get(..open) else { return false };
        let Some(prefix) = head.trim_end_matches([' ', '\t']).strip_suffix(':') else { return false };
        let mut end = open;
        for field in fields {
            if field.name.is_some() || self.expr_ty[field.value.0 as usize] != self.types.void { return false; }
            let (Expr::Call { callee, .. }, call) = arena.get_expr(field.value) else { return false };
            let mut root = *callee;
            while let Expr::Field { base, .. } = arena.get_expr(root).0 { root = *base; }
            let (Expr::Ident(name), ident) = arena.get_expr(root) else { return false };
            // A leading with(x) would become a scope after removing the colon.
            if name == "with" || ident.file != span.file { return false; }
            let Some(gap) = f.src.get(end..ident.start as usize) else { return false };
            if end == open {
                if gap.trim_end() != "{" { return false; }
            } else {
                let sep = gap.trim();
                if sep != ";" && !(sep.is_empty() && gap.contains('\n')) { return false; }
            }
            end = call.end as usize;
        }
        let Some(tail) = f.src.get(end..span.end as usize).and_then(|s| s.strip_suffix('}')) else { return false };
        if !matches!(tail.trim(), "" | ";") { return false; }
        if !arena.stmts.iter().any(|(s, _)| matches!(s,
            Stmt::If { then_body, elifs, else_body, .. } if elifs.is_empty() && else_body.is_empty()
            && is_body(then_body)
        )) { return false; }
        report_block_colon(self.diags, span, prefix, "remove `:` before `{ ... }` for a statement block");
        true
    }

    // Within a handler, `!tag { ... }` can also be a negation followed by a record.
    // Only offer the explicit spelling after name resolution has failed.
    fn nested_handler(&self, span: Span, name: &str) -> bool {
        let Some(file) = self.sm.files.get(span.file.0 as usize) else { return false };
        let Some((head, tail)) = file.src.split_at_checked(span.end as usize) else { return false };
        head.strip_suffix(name).and_then(|s| s.strip_suffix('!')).is_some_and(|s| s.trim_ascii_end().ends_with(')'))
            && tail.trim_ascii_start().starts_with('{')
    }

    pub(super) fn report_fn_pointer_capture(&mut self, ctx: &FnCtx, id: ExprId, span: Span, name: &str, call: bool) -> bool {
        if !ctx.fn_id.is_some_and(|fid| self.fn_pointer_hints.contains(&(fid, id))) { return false; }
        let kind = if call { "function" } else { "identifier" };
        self.diags.error("E108", span, format!("undefined {kind} '{name}'. A 'fn' value cannot capture this binding. Use 'Fn' for a scoped closure"));
        true
    }

    pub(super) fn suggest_name(&mut self, ctx: &FnCtx, span: Span, name: &str, module: Option<usize>, call: bool) {
        let mut choice = Choice::new(name);
        let mi = module.unwrap_or(ctx.module);
        if module.is_none() {
            for (n, t, _) in ctx.scopes.iter().chain(&ctx.captures) {
                if !call || matches!(self.types.get(*t), Ty::FnPtr { .. } | Ty::Closure { .. }) { choice.add(n); }
            }
            if let Some(s) = ctx.recv { choice.fields(self, ctx, s, call.then(MethodUse::default)); }
            if !call { for binding in &ctx.withs { choice.fields(self, ctx, binding.record, None); } }
        }
        let mut add = |n: &String| if !self.hidden(ctx.module, mi, n) { choice.add(n); };
        self.fn_map[mi].keys().for_each(&mut add);
        if call {
            self.generic_fns[mi].keys().for_each(&mut add);
            self.extern_map[mi].keys().for_each(&mut add);
        } else {
            self.global_map[mi].keys().for_each(&mut add);
            self.consts[mi].keys().for_each(&mut add);
            self.const_array_map[mi].keys().for_each(&mut add);
        }
        // A private field in a nearer `with` can hide an otherwise visible spelling.
        if module.is_none() && !choice.ambiguous && let Some(n) = choice.hit.as_deref()
            && ctx.binding(n).is_none()
            && let Some(im @ ImplicitField::WithField(_, sid, i)) = self.lookup_implicit_field(ctx, n)
            && self.field_hidden(ctx.module, sid, i) && (!call || self.callable_field(self.implicit_field_ty(im)))
        {
            choice.hit = None;
        }
        if module.is_none() && !call && name == "move" && choice.hit.is_none()
            && let Some(tail) = self.sm.files.get(span.file.0 as usize).and_then(|f| f.src.get(span.end as usize..))
            && let Some(header) = tail.trim_start_matches([' ', '\t']).strip_prefix('|')
            && let Some((params, _)) = header.lines().next().and_then(|line| line.split_once('|'))
        {
            let msg = if params.trim_matches([' ', '\t', '\r']).is_empty() {
                "undefined identifier 'move'. Use 'move || { x+1 }' or indent the body after 'move ||:'"
            } else {
                "undefined identifier 'move'. Add a block after the closing '|', as in 'move |x uint| { x+1 }'"
            };
            self.diags.error("E108", span, msg);
            return;
        }
        if module.is_none() && !call && name == "null" && choice.hit.is_none() && !choice.ambiguous {
            choice.hit = Some("none".into());
            let end = span.end as usize;
            if let Some(start) = end.checked_sub(4).filter(|&s| {
                self.sm.files.get(span.file.0 as usize).and_then(|f| f.src.get(s..end)) == Some("null")
            }) {
                self.diags.push_suggest_raw("E108", Span::new(span.file, start, end),
                    "undefined identifier 'null' (use 'none' for empty optionals)".into(), "none".into());
                return;
            }
            self.diags.error("E108", span, "undefined identifier 'null' (use 'none' for empty optionals)");
            return;
        }
        if module.is_none() && !call && choice.hit.is_none() && !choice.ambiguous && let Some(tag) = &ctx.catch_tag {
            if self.nested_handler(span, name) {
                self.diags.error("E108", span, format!("undefined identifier '{name}' (use '!{name}: {{ ... }}' for a nested handler)"));
                return;
            }
            if tag == name {
                self.diags.error("E108", span, format!("undefined identifier '{name}' (catch arm '!{name}:' filters error tag '{name}', use '!_ as {name}:' to bind the error tag name as 'str')"));
                return;
            }
        }
        let kind = if call { "function" } else if module.is_some() { "symbol" } else { "identifier" };
        let mut msg = format!("undefined {kind} '{name}'");
        if let Some(mi) = module && choice.needs_guide() { Self::std_hint(self.std_name(mi), &mut msg); }
        if call && module.is_none() && choice.hit.is_none() && !choice.ambiguous
            && let Some(payload) = self.error_tag_call(ctx, name)
        {
            let arg = if payload { "(value)" } else { "" };
            msg.push_str(&format!(". Raise this error with the statement 'fail {name}{arg}'"));
        }
        choice.report(self, "E108", span, msg);
    }

    fn error_tag_call(&self, ctx: &FnCtx, tag: &str) -> Option<bool> {
        if ctx.in_defer || ctx.in_ens { return None; }
        let sig = &self.fns[ctx.fn_id?.0 as usize];
        let errors = if let Some(set) = &sig.errs_explicit { set } else {
            // A helper may have written the error set in place of its result type.
            if sig.fallible || sig.ret != self.types.error { return None; }
            let ret = self.modules[sig.module].decls.iter().find_map(|d| match d {
                Decl::Fn(f) if f.span == sig.span => f.ret.as_ref(),
                _ => None,
            })?;
            let TypeExpr::Named(alias) = ret else { return None };
            if ctx.type_subst.contains_key(alias) { return None; }
            let (mi, name) = self.err_alias_target(sig.module, alias)?;
            self.err_aliases.get(&(mi, name.to_owned()))?
        };
        let ty = errors.member(tag)?.0;
        if ty.is_some_and(|t| self.unresolved_named_arg(t)) { return None; }
        Some(ty.is_some())
    }

    pub(super) fn check_map_key(&mut self, tmpl_mod: usize, name: &str, args: &[TyId], span: Span, report: bool) -> bool {
        if args.len() != 2 || super::safety_util::std_short_name(self.mod_meta(), tmpl_mod) != Some("map")
            || !matches!(name, "Map" | "new" | "with_cap" | "new_keyed" | "new_random")
        { return true; }
        let k = args[0];
        if k == self.types.error || k == NO_TY { return true; }
        let ok = match *self.types.get(k) {
            Ty::Str | Ty::Bool | Ty::Int { .. } => true,
            Ty::Enum(eid) => !self.types.enums[eid.0 as usize].is_tagged,
            _ => false,
        };
        if !ok && report {
            self.diags.error("E116", span, format!(
                "map.Map key type '{}' is not supported: keys must be 'str', integer, 'bool', or a plain enum (use 'std/owned_map.OwnedStrMap<V>' for owned string keys)",
                self.types.display(k)
            ));
        }
        ok
    }

    pub(super) fn index_hint(&self, bt: TyId) -> &'static str {
        let Ty::Struct(sid) = *self.types.get(bt) else { return "" };
        let si = &self.types.structs[sid.0 as usize];
        let base = si.generic_origin.as_ref().map_or(si.name.as_str(), |(_, n, _)| n.as_str());
        if super::safety_util::std_short_name(self.mod_meta(), si.module) == Some("map")
            && matches!(base, "StrMap" | "U64Map" | "Map")
        {
            " (use '.get(k)' or '.set(k, v)')"
        } else {
            ""
        }
    }

    pub(super) fn suggest_literal_field(&mut self, ctx: &FnCtx, ty: TyId, (span, value): (Span, Span),
        name: Option<&str>, occupied: &[bool]) {
        let Some(name) = name else {
            self.diags.error("E115", span, format!("too many fields in literal for struct '{}'", self.types.display(ty)));
            return;
        };
        let mut choice = Choice::new(name);
        // A shorthand key is also the binding used to supply its value.
        if span.start != value.start && let Ty::Struct(sid) = *self.types.get(ty) {
            choice.fields(self, ctx, sid, None);
            if let Some(hit) = &choice.hit && !choice.ambiguous {
                choice.ambiguous = self.types.structs[sid.0 as usize].field_index(hit).is_some_and(|k| occupied[k]);
            }
        }
        choice.report(self, "E115", span, format!("struct '{}' has no field '{name}'", self.types.display(ty)));
    }

    fn visible_enum_module(&self, from: usize, eid: EnumId) -> Option<usize> {
        let en = &self.types.enums[eid.0 as usize];
        let name = en.generic_origin.as_ref().map_or(en.name.as_str(), |(_, n, _)| n);
        (en.module < self.modules.len() && !self.hidden(from, en.module, name)).then_some(en.module)
    }

    fn written_numeric_selector(&self, span: Span, name: &str) -> Option<(Span, &str)> {
        let index = name.strip_prefix('_')?;
        if index.is_empty() || !index.bytes().all(|b| b.is_ascii_digit()) { return None; }
        let src = &self.sm.files.get(span.file.0 as usize)?.src;
        let end = span.end as usize;
        // This span ends at the selector token, which may use a radix or separators.
        let written = src.get(span.start as usize..end)?
            .rsplit(|c: char| !c.is_ascii_alphanumeric() && c != '_').next()?;
        written.as_bytes().first()?.is_ascii_digit()
            .then(|| (Span::new(span.file, end - written.len(), end), written))
    }

    pub(super) fn suggest_member(&mut self, ctx: &FnCtx, span: Span, ty: TyId, name: &str,
        method: Option<(&super::call::CallSite<'_>, &[TyId])>) {
        if let Some((site, written)) = self.written_numeric_selector(span, name) {
            let message = format!("type '{}' has no positional member '.{written}'", self.diagnostic_type(ty));
            self.diags.error("E109", site, message);
            return;
        }
        let mut choice = Choice::new(name);
        let mut enum_id = None;
        let call = method.is_some();
        let usage = method.map(|(site, extra)| MethodUse {
            site: Some(site),
            extra,
            expected: site.expected.filter(|&t| t != NO_TY && t != self.types.void && t != self.types.error),
        });
        let record = self.types.source_record(ty);
        if let Some((sid, _)) = record {
            choice.fields(self, ctx, sid, usage);
        } else if !call && (self.types.is_slice_like(ty) || matches!(self.types.get(ty), Ty::Array { .. })) {
            choice.add("len"); choice.add("ptr");
        } else if let Some(usage) = usage && let Some((eid, _)) = self.types.enum_id_of(ty) {
            enum_id = Some(eid);
            choice.enum_methods(self, ctx, eid, usage);
        }
        let kind = if call { "method" } else { "field or method" };
        let mut msg = format!("type '{}' has no {kind} '{name}'", self.diagnostic_type(ty));
        if !self.freestanding && let Ty::Ptr { is_const, inner } = *self.types.get(ty)
            && self.types.is_opt(inner)
        {
            msg.push_str(if is_const {
                " (borrow the payload with 'opt.as_ref(slot)' from 'std/opt')"
            } else {
                " (borrow the payload with 'opt.as_ref(slot)' or 'opt.as_mut(slot)' from 'std/opt')"
            });
        } else if call && name == "at" && matches!(self.types.get(ty), Ty::Slice { .. } | Ty::Bytes) {
            msg.push_str(" (check 'i < xs.len' before borrowing '&xs[i]' or iterate with 'iter.refs(xs)')");
        } else if call && choice.needs_guide() {
            if ty == self.types.str_ && !matches!(name, "len" | "ptr") {
                if let Some(prefix) = self.str_prefix(ctx, name) {
                    msg.push_str(&format!(" (call '{prefix}.{name}' with the string first)"));
                } else { Self::std_hint(Some("str"), &mut msg); }
            } else if let Some((sid, _)) = record {
                let info = &self.types.structs[sid.0 as usize];
                let base = info.generic_origin.as_ref().map_or(&info.name, |(_, n, _)| n);
                if !self.hidden(ctx.module, info.module, base) { Self::std_hint(self.std_name(info.module), &mut msg); }
            } else if let Some(module) = enum_id.and_then(|id| self.visible_enum_module(ctx.module, id)) {
                Self::std_hint(self.std_name(module), &mut msg);
            }
        }
        choice.report(self, "E109", span, msg);
    }

    pub(super) fn suggest_ctor(&mut self, span: Span, name: &str, variants: &[EnumVariant]) {
        let mut choice = Choice::new(name);
        for v in variants { choice.add(&v.name); }
        choice.report(self, "E107", span, format!("unknown enum variant '{name}'"));
    }

    fn suggest_variant(&mut self, span: Span, name: &str, target: Option<(EnumId, usize)>) {
        let mut choice = Choice::new(name);
        let mut msg = format!("unknown enum variant '{name}'");
        if let Some((id, module)) = target {
            for v in &self.types.enums[id.0 as usize].variants { choice.add(&v.name); }
            if choice.needs_guide() { Self::std_hint(self.std_name(module), &mut msg); }
        }
        choice.report(self, "E107", span, msg);
    }

    pub(super) fn checked_variant(&mut self, ctx: &FnCtx, eid: EnumId, name: &str, span: Span) -> Option<(EnumId, usize)> {
        let idx = self.types.enums[eid.0 as usize].variant_index(name);
        if ctx.report && idx.is_none() && let Some(module) = self.visible_enum_module(ctx.module, eid) {
            self.suggest_variant(span, name, Some((eid, module)));
        }
        idx.map(|i| (eid, i))
    }

    pub(super) fn suggest_dot(&mut self, from: usize, span: Span, name: &str, expected: Option<TyId>) {
        let eid = expected.and_then(|t| if let Ty::Enum(e) = self.types.get(t) { Some(*e) } else { None });
        let target = eid.and_then(|id| self.visible_enum_module(from, id).map(|mi| (id, mi)));
        self.suggest_variant(span, name, target);
    }
}
