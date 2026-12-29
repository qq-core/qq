mod opaque_tag;

use super::Parser;
use crate::ast::{Arena, Decl, ImportDecl, ImportItems, Module};
use crate::lexer::{TokKind, Token};
use crate::span::{DiagBag, FileId, Fix, SourceFile, Span};
use crate::types::Intrinsic;

pub fn parse_module(name: String, file: FileId, tokens: &[Token], arena: &mut Arena, diags: &mut DiagBag) -> Module {
    parse_module_with_source(name, file, tokens, arena, diags, None)
}

pub(crate) fn parse_module_with_source(
    name: String, file: FileId, tokens: &[Token], arena: &mut Arena, diags: &mut DiagBag, source: Option<&SourceFile>,
) -> Module {
    let first_diag = diags.items.len();
    let init = tokens.first().map_or(0, |t| t.span.start as usize);
    let mut p = Parser {
        source, branch_pairs: Vec::new(),
        format_tail: None, literal_sources: &[], tokens, pos: 0, list_body: (0, 0), prev_span: Span::new(file, init, init),
        no_inline_catch: false, in_inline_arm: false, stop_at_as: false, in_call_arg: false, in_list_item: false, in_brace: false,
        spaced_record: false,
        type_tail: None, inline_if: false, value_end: 0, depth: 0, brace_depth: 0, brace_close: Vec::new(), scalar_receivers: Vec::new(), arena, diags,
        bounded_annotation: false, statement_line: Default::default(),
    };
    let (mut imports, mut decls) = (Vec::new(), Vec::new());
    let mut has_pkg = false;
    p.skip_nl();
    while !p.at(&TokKind::Eof) {
        let before = p.pos;
        let doc = p.collect_docs();
        if p.at(&TokKind::Eof) { break; }
        let reexport = p.at(&TokKind::Pub) && matches!(p.peek(1).kind, TokKind::Import);
        if reexport { p.bump(); }
        if p.at(&TokKind::Import) {
            let errors = p.diags.items.len();
            let start = p.cur().span;
            let import = p.parse_import(reexport);
            if p.diags.items.len() == errors {
                let selected = matches!(import.items, ImportItems::List(_));
                if selected && p.at(&TokKind::As) {
                    p.diags.error("E012", p.cur().span,
                        "select symbols by their declared names. Use 'import a/b as m' to alias a module");
                } else if reexport && !selected {
                    let msg = if import.alias.is_some() { "use 'pub import a/b: c' to re-export a symbol without a module alias" }
                        else { "list the names to re-export after `:`" };
                    p.diags.error("E012", start, msg);
                }
            }
            if p.diags.items.len() == errors {
                imports.push(import);
            } else {
                // A partial path must not reach the resolver.
                if let Some(n) = p.after_brace(0) { p.pos += n; }
                if !p.at_stmt_end() { p.recover_decl(); }
            }
        } else {
            let attr = if p.at(&TokKind::At) && matches!(&p.peek(1).kind, TokKind::Ident(s) if s == "non_exhaustive") {
                let at = p.bump().span;
                p.bump();
                while p.eat(&TokKind::Newline) {}
                Some(at)
            } else { None };
            let intrinsic = if attr.is_none() && p.at(&TokKind::At) && matches!(&p.peek(1).kind, TokKind::Ident(s) if s == "intrinsic") {
                let Some(tag) = p.parse_intrinsic() else { p.recover_decl(); p.skip_nl(); continue; };
                Some(tag)
            } else { None };
            let pkg = p.eat_pkg();
            if let Some(at) = attr && !p.at(&TokKind::Enum) && !(p.at(&TokKind::Pub) && matches!(p.peek(1).kind, TokKind::Enum)) {
                p.diags.error("E012", at, "'@non_exhaustive' must precede an enum declaration");
                p.recover_decl();
            } else if let Some(mut d) = p.parse_decl(doc) {
                if let (Some(at), Decl::Enum { non_exhaustive, span, .. }) = (attr, &mut d) {
                    *non_exhaustive = true;
                    span.start = at.start;
                }
                if let Some((at, tag)) = intrinsic {
                    if let Decl::Fn(f) = &mut d && f.recv.is_none() && f.type_params.is_empty() {
                        f.intrinsic = Some(tag);
                        f.span.start = at.start;
                    } else {
                        p.diags.error("E012", at, "'@intrinsic' requires a non-generic free function");
                    }
                }
                if pkg {
                    match &mut d {
                        Decl::Fn(f) => f.is_pkg = true,
                        Decl::Const { is_pkg, .. } | Decl::Struct { is_pkg, .. }
                        | Decl::Enum { is_pkg, .. } => *is_pkg = true,
                        _ => unreachable!(),
                    }
                    has_pkg = true;
                } else if !has_pkg && let Decl::Struct { fields, .. } = &d {
                    has_pkg = fields.iter().any(|f| f.is_pkg);
                }
                decls.push(d);
            }
        }
        p.skip_nl();
        if p.pos == before && !p.at(&TokKind::Eof) {
            p.bump();
            p.recover_line();
        }
    }
    if let Some(i) = p.diags.items[first_diag..].iter().position(|d| d.code == "E020") {
        // The nesting guard consumed the rest of the module. Ignore missing delimiters on unwind.
        p.diags.items.truncate(first_diag + i + 1);
        decls.clear();
        has_pkg = false;
    }
    Module { name, file, is_std: false, is_std_child_proc: false, has_pkg, origin: 0, imports, decls }
}

impl Parser<'_> {
    fn parse_intrinsic(&mut self) -> Option<(Span, Intrinsic)> {
        let at = self.bump().span;
        self.bump();
        let (TokKind::LParen, TokKind::Ident(name), TokKind::RParen) = (&self.cur().kind, &self.peek(1).kind, &self.peek(2).kind) else {
            self.diags.error("E012", at, "expected '@intrinsic(name)'");
            return None;
        };
        let tag = match name.as_str() {
            "crc32_ieee" => Intrinsic::Crc32Ieee,
            "utf8_valid" => Intrinsic::Utf8Valid,
            "f64_sqrt" => Intrinsic::F64Sqrt,
            "f32_sqrt" => Intrinsic::F32Sqrt,
            "f64_abs" => Intrinsic::F64Abs,
            "f32_abs" => Intrinsic::F32Abs,
            "f64_trunc" => Intrinsic::F64Trunc,
            "f64_floor" => Intrinsic::F64Floor,
            "f64_ceil" => Intrinsic::F64Ceil,
            "f64_round" => Intrinsic::F64Round,
            "bits64" => Intrinsic::Bits64,
            _ => {
                self.diags.error("E012", at, "unknown intrinsic");
                return None;
            }
        };
        self.bump();
        self.bump();
        self.bump();
        while self.eat(&TokKind::Newline) {}
        Some((at, tag))
    }

    // Precompute matching '}' index + 1 lazily so nested brace lookaheads stay O(1).
    pub(super) fn build_brace_close(&mut self) {
        self.brace_close.resize(self.tokens.len(), 0);
        let mut stack = Vec::new();
        for (i, t) in self.tokens.iter().enumerate() {
            match t.kind {
                TokKind::LBrace => stack.push(i),
                // A method may inherit a scalar spelling from a receiver declared later.
                TokKind::Lt if i >= 2 && matches!(self.tokens[i - 2].kind, TokKind::Struct | TokKind::Packed | TokKind::Enum) => {
                    let TokKind::Ident(recv) = &self.tokens[i - 1].kind else { continue };
                    for param in &self.tokens[i + 1..] {
                        match &param.kind {
                            TokKind::Ident(n) if crate::types::is_scalar_type_name(n) => self.scalar_receivers.push((recv, n)),
                            TokKind::Ident(_) | TokKind::Comma | TokKind::Newline | TokKind::Doc(_) => {}
                            _ => break,
                        }
                    }
                }
                TokKind::RBrace => if let Some(o) = stack.pop() { self.brace_close[o] = (i + 1) as u32; },
                _ => {}
            }
        }
    }

    pub(super) fn parse_opaque_struct(&mut self, start: Span, doc: String) -> Decl {
        let (name, name_span) = self.expect_ident("extern struct name");
        let span = self.span_from(start);
        if !name.is_empty() && !opaque_tag::valid(&name) {
            self.diags.error("E116", name_span, "extern struct name must be an available C tag");
        }
        if !self.at_stmt_end() {
            self.diags.error("E010", self.cur().span, "extern struct needs only a name");
            self.recover_decl();
        }
        Decl::Struct { is_pkg: false, name, type_params: Vec::new(), packed: false, opaque: true, fields: Vec::new(), doc, span }
    }

    // Keep pkg(...), pkg.method(...) and typed constants named pkg ordinary identifiers.
    fn eat_pkg(&mut self) -> bool {
        if !matches!(&self.cur().kind, TokKind::Ident(s) if s == "pkg") { return false; }
        let mark = self.save();
        self.bump();
        let prefix = match self.cur().kind {
            TokKind::Struct | TokKind::Packed | TokKind::Enum | TokKind::Const | TokKind::Bang => true,
            TokKind::Fn => !matches!(self.peek(1).kind, TokKind::LParen),
            TokKind::Extern => matches!(self.peek(1).kind, TokKind::Struct),
            TokKind::Ident(_) => self.is_fn_decl(),
            _ => false,
        };
        if !prefix { self.restore(mark); }
        prefix
    }

    // A rejected header owns its indented body, but never the declaration after the dedent.
    pub(super) fn recover_decl(&mut self) {
        if self.eat(&TokKind::Indent) { self.recover_indent(); return; }
        if self.eat(&TokKind::Dedent) { return; }
        while !matches!(self.cur().kind, TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::Eof) { self.bump(); }
        if self.eat(&TokKind::Newline) && self.eat(&TokKind::Indent) { self.recover_indent(); }
    }

    pub(super) fn recover_method(&mut self) {
        let mut depth = 0;
        while !self.at_stmt_end() {
            match self.cur().kind {
                TokKind::Comma if depth == 0 => break,
                TokKind::LParen => depth += 1,
                TokKind::RParen if depth > 0 => depth -= 1,
                _ => {}
            }
            self.bump();
        }
    }

    pub(super) fn recover_local_import(&mut self, start: Span) {
        self.diags.error("E010", start, "move this import to module scope");
        self.bump();
        let quoted = matches!(self.cur().kind, TokKind::Str(_));
        if self.cur().nl_before || !(quoted || self.at_ident()) { return; }
        self.bump();
        // Leave a spaced `.Variant` for the enclosing match arm.
        while !quoted && !self.cur().nl_before && (self.at(&TokKind::Slash)
            || self.at(&TokKind::Dot) && !self.cur().ws_before)
        {
            if self.peek(1).nl_before || !matches!(self.peek(1).kind, TokKind::Ident(_)) { break; }
            self.bump();
            self.bump();
        }
        let (sep, next) = (self.cur(), self.peek(1));
        if sep.nl_before || next.nl_before { return; }
        let selecting = sep.kind == TokKind::Colon;
        if matches!(sep.kind, TokKind::Slash | TokKind::Colon) && next.kind == TokKind::LBrace {
            self.recover_import_group();
            return;
        }
        let suffix = match sep.kind {
            TokKind::As | TokKind::Colon => matches!(next.kind, TokKind::Ident(_)),
            TokKind::Dot => next.kind == TokKind::Star
                || !sep.ws_before && matches!(next.kind, TokKind::Ident(_)),
            _ => false,
        };
        if !suffix { return; }
        self.bump();
        self.bump();
        if !selecting { return; }
        while self.at(&TokKind::Comma) && !self.cur().nl_before {
            if self.peek(1).nl_before || !matches!(self.peek(1).kind, TokKind::Ident(_)) { break; }
            let after = self.peek(2);
            // A line break inside parentheses does not separate a closure or match arm header.
            let starts_stmt = match &after.kind {
                TokKind::Ident(s) => !matches!(s.as_str(), "and" | "or" | "is"),
                TokKind::Import | TokKind::Return | TokKind::Fail | TokKind::Break | TokKind::Continue
                | TokKind::Defer | TokKind::If | TokKind::Match | TokKind::While | TokKind::For | TokKind::Trust => true,
                _ => false,
            };
            let ends = matches!(after.kind, TokKind::Comma | TokKind::RBrace | TokKind::Newline | TokKind::Doc(_)
                | TokKind::Dedent | TokKind::Semi | TokKind::Eof | TokKind::Else | TokKind::Elif);
            if !(ends || after.nl_before && starts_stmt) { break; }
            self.bump();
            self.bump();
        }
    }

    fn recover_import_group(&mut self) {
        // A missing selector brace must leave enclosing delimiters for their parsers.
        let mut want_name = true;
        for i in 2.. {
            match self.peek(i).kind {
                TokKind::RBrace => { self.pos += i; self.bump(); return; }
                TokKind::Ident(_) if want_name => want_name = false,
                TokKind::Comma if !want_name => want_name = true,
                TokKind::Newline => {},
                _ => return,
            }
        }
    }

    fn parse_import(&mut self, reexport: bool) -> ImportDecl {
        const PUB_HINT: &str = "write 'pub import a/b: c' to re-export a symbol";
        let start = self.bump().span;
        let mut quoted = false;
        let mut path = if let TokKind::Str(b) = &self.cur().kind {
            quoted = true;
            let s = String::from_utf8_lossy(b).into_owned();
            self.bump();
            s
        } else {
            let (mut p, _) = self.expect_ident("module path");
            while self.eat(&TokKind::Slash) {
                if self.at(&TokKind::LBrace) {
                    let msg = if reexport { PUB_HINT } else { "write one import per module, as in 'import a/b'" };
                    self.diags.error("E010", self.cur().span, msg);
                    break;
                }
                p.push('/');
                p.push_str(&self.expect_ident("module path segment").0);
            }
            p
        };
        if self.at(&TokKind::Dot) && matches!(self.peek(1).kind, TokKind::Ident(_)) {
            let dot_sp = self.bump().span;
            if quoted {
                self.recover_quoted_import_selector(dot_sp);
                return ImportDecl { path, alias: None, items: ImportItems::None, reexport, target: None, span: self.span_from(start) };
            }
            self.parse_dotted_import(&mut path, dot_sp, reexport.then_some(PUB_HINT));
        }
        let (alias, items) = if self.eat(&TokKind::Dot) {
            self.expect(&TokKind::Star, "`*`");
            (None, ImportItems::All)
        } else if self.eat(&TokKind::Colon) {
            let sep = self.prev_span;
            if self.at(&TokKind::Colon) && sep.end == self.cur().span.start {
                let both = Span { end: self.bump().span.end, ..sep };
                if !reexport && !quoted && path == "std" && matches!(self.cur().kind, TokKind::Ident(_))
                    && matches!(self.peek(1).kind, TokKind::Newline | TokKind::Semi | TokKind::Eof | TokKind::As)
                {
                    self.diags.error_fix("E010", both, "use '/' in module paths, as in 'import std/str'",
                        Fix { line: 0, at: sep.start as usize, old: "::".into(), new: "/".into() });
                } else {
                    let generic = if reexport { PUB_HINT } else { "write 'import a/b' for a module or 'import a: b' for a symbol" };
                    let hint = if !quoted && let TokKind::Ident(module) = &self.cur().kind
                        && self.peek(1).kind == TokKind::Colon && self.peek(2).kind == TokKind::Colon
                        && self.peek(1).span.end == self.peek(2).span.start
                    {
                        let module = module.clone();
                        self.bump();
                        self.bump();
                        self.bump();
                        let head = if reexport { "pub import" } else { "import" };
                        if let TokKind::Ident(symbol) = &self.cur().kind
                            && matches!(self.peek(1).kind, TokKind::Newline | TokKind::Semi | TokKind::Eof)
                        {
                            Some(format!("write '{head} {path}/{module}: {symbol}' to select a module symbol"))
                        } else if self.at(&TokKind::LBrace) {
                            Some(format!("write '{head} {path}/{module}: a, b' to select symbols"))
                        } else { None }
                    } else { None };
                    self.diags.error("E010", both, hint.as_deref().unwrap_or(generic));
                }
                (None, ImportItems::None)
            } else if self.at(&TokKind::LBrace) {
                let msg = if reexport { PUB_HINT } else { "write 'import a: b, c' to select symbols" };
                self.diags.error("E010", self.cur().span, msg);
                (None, ImportItems::None)
            } else {
                let mut list = vec![self.expect_ident("imported symbol")];
                while self.eat(&TokKind::Comma) && !self.at_stmt_end() {
                    list.push(self.expect_ident("imported symbol"));
                }
                (None, ImportItems::List(list))
            }
        } else {
            (self.eat(&TokKind::As).then(|| self.expect_ident("import alias").0), ImportItems::None)
        };
        ImportDecl { path, alias, items, reexport, target: None, span: self.span_from(start) }
    }
}
