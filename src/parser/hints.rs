use crate::lexer::TokKind;
use crate::span::{Fix, Span};

use super::Parser;
mod catch_group;

impl Parser<'_> {
    pub(super) fn recover_fail_name(&mut self) -> (String, Span) {
        let token = self.bump();
        self.diags.error("E011", token.span, "'fail' is reserved. Use 'failed' or another name.");
        ("fail".into(), token.span)
    }

    pub(super) fn recover_quoted_import_selector(&mut self, dot: Span) {
        while matches!(self.cur().kind, TokKind::Ident(_)) {
            self.bump();
            if !self.eat(&TokKind::Comma) { break; }
        }
        let msg = "use ':' to select names from a quoted module path";
        if matches!(self.cur().kind, TokKind::Newline | TokKind::Semi | TokKind::Eof) {
            self.diags.error_fix("E010", dot, msg,
                Fix { line: 0, at: dot.start as usize, old: ".".into(), new: ":".into() });
        } else {
            self.diags.error("E010", dot, msg);
        }
    }

    pub(super) fn parse_dotted_import(&mut self, path: &mut String, mut dot_sp: Span, public_hint: Option<&str>) {
        if let Some(hint) = public_hint {
            let mut next = 1;
            while matches!(self.peek(next).kind, TokKind::Dot | TokKind::Slash)
                && matches!(self.peek(next + 1).kind, TokKind::Ident(_)) { next += 2; }
            if self.peek(next).kind != TokKind::Colon {
                self.diags.error("E010", dot_sp, hint);
                self.pos += next;
                return;
            }
        }
        loop {
            self.diags.error_fix(
                "E010",
                dot_sp,
                "use '/' in module import paths: 'import a/b'",
                Fix { line: 0, at: dot_sp.start as usize, old: ".".into(), new: "/".into() },
            );
            let (seg, _) = self.expect_ident("module path segment");
            if !seg.is_empty() {
                path.push('/');
                path.push_str(&seg);
            }
            if !self.at(&TokKind::Dot) || !matches!(self.peek(1).kind, TokKind::Ident(_)) {
                break;
            }
            dot_sp = self.bump().span;
        }
    }

    /// Detects top-level `use a.b` / `use a/b` or `def foo(...)`.
    /// Returns 0 for normal decl, 1 if `use` error consumed, 2 if `def` skipped before fn decl.
    pub(super) fn check_top_transfer_habit(&mut self) -> u8 {
        let TokKind::Ident(s) = &self.cur().kind else { return 0 };
        match s.as_str() {
            "use" if matches!(self.peek(1).kind, TokKind::Ident(_))
                && matches!(self.peek(2).kind, TokKind::Dot | TokKind::Slash) =>
            {
                let sp = self.cur().span;
                self.diags.error("E010", sp, "use 'import' for modules at top level (e.g. 'import std/fs')");
                self.recover_line();
                1
            }
            "def" if matches!(self.peek(1).kind, TokKind::Ident(_))
                && matches!(self.peek(2).kind, TokKind::LParen | TokKind::Lt) =>
            {
                let sp = self.bump().span;
                self.diags.error("E010", sp, "functions in qq do not use 'def': write 'foo(...)'");
                2
            }
            "func" if matches!(self.peek(1).kind, TokKind::Ident(_))
                && matches!(self.peek(2).kind, TokKind::LParen | TokKind::Lt) =>
            {
                let sp = self.cur().span;
                let next = self.peek(1).span;
                let msg = "functions in qq omit 'func': write 'name(...):'";
                let mut old = String::from("func");
                let tail = next.start.saturating_sub(sp.end) as usize;
                for _ in 0..tail { old.push(' '); }
                if next.start > sp.start && old.len() == (next.start - sp.start) as usize {
                    self.diags.error_fix("E010", sp, msg, Fix {
                        line: 0, at: sp.start as usize, old, new: String::new() });
                } else {
                    self.diags.error("E010", sp, msg);
                }
                self.bump();
                2
            }
            _ => 0,
        }
    }

    pub(super) fn eat_pipe_effect_sep(&mut self, forward: bool) -> bool {
        if !self.at(&TokKind::Pipe) { return false; }
        if !matches!(self.peek(1).kind, TokKind::Ident(_)) && !(forward && self.peek(1).kind == TokKind::DotDot) {
            return false;
        }
        let sp = self.bump().span;
        self.diags.error_fix(
            "E010",
            sp,
            "separate effects with spaces: 'uses io alloc'",
            Fix { line: 0, at: sp.start as usize, old: "|".into(), new: " ".into() },
        );
        true
    }

    pub(super) fn check_stmt_trailing_habit(&mut self) {
        if self.in_call_arg { return; }
        match &self.cur().kind {
            TokKind::Ident(s) if s == "or"
                && matches!(self.peek(1).kind, TokKind::LBrace | TokKind::Return | TokKind::Break
                    | TokKind::Continue) =>
            {
                let sp = self.bump().span;
                self.diags.error(
                    "E010",
                    sp,
                    "unexpected 'or': handle errors with '!_: ...' or 'catch { _: ... }', \
                        optionals with 'else ...' or '??'",
                );
                if self.at(&TokKind::LBrace) {
                    let _ = self.parse_block();
                } else {
                    self.recover_line();
                }
            }
            TokKind::Bang if !self.at_inline_catch(0) && !self.cur().ws_before => {
                let sp = self.bump().span;
                self.diags.error(
                    "E010",
                    sp,
                    "unexpected '!': propagate errors with '?' or handle with '!tag: ...'",
                );
            }
            _ => {}
        }
    }

    // Another declaration can follow an inline function on the same line.
    // Preserve its header, including type arguments closed by '>=' or '>>='.
    fn may_start_decl(&self) -> bool {
        use TokKind::*;
        let (mut depth, mut params, mut generic) = (0, false, false);
        for (i, t) in self.tokens.iter().enumerate().skip(self.pos) {
            match &t.kind {
                LParen => { depth += 1; params = true; }
                LBrack | QLBrack => depth += 1,
                RParen | RBrack if depth > 0 => depth -= 1,
                _ if depth > 0 => {}
                Newline | Dedent | Semi | Eof => break,
                Eq | Colon | LBrace | Match => return true,
                Lt if !t.ws_before =>
                    generic |= self.peek(i + 1 - self.pos).kind == LParen || self.starts_type_at(i + 1),
                GtEq | ShrEq if generic => return true,
                Ident(s) if params && (s == "req" || s == "ens") => return true,
                _ => {}
            }
        }
        false
    }

    // Only after a required delimiter or statement boundary failed. In comma-free
    // argument lists and braced blocks these names can be separate expressions.
    pub(super) fn recover_bool_words(&mut self) -> bool { self.recover_bool_tail(false) }

    pub(super) fn recover_bool_tail(&mut self, inline_fn: bool) -> bool {
        let mut reported = false;
        while self.pos < self.tokens.len() && let Some(prev) = self.previous_source_token() {
            let infix = matches!(&self.cur().kind, TokKind::Ident(s) if s == "and" || s == "or");
            if !infix && !matches!(&prev.kind, TokKind::Ident(s) if s == "not") { break; }
            if !matches!(self.peek(usize::from(infix)).kind, TokKind::Ident(_) | TokKind::LParen
                | TokKind::True | TokKind::False | TokKind::Bang | TokKind::Star
                | TokKind::Int(_) | TokKind::Float(_) | TokKind::Char(_) | TokKind::Str(_)) { break; }
            if !reported {
                if inline_fn && self.may_start_decl() { return false; }
                let sp = if infix { self.cur().span } else { prev.span };
                self.diags.error("E010", sp, "use '&&' for 'and', '||' for 'or' and '!' for 'not'");
                if inline_fn { self.recover_line(); return true; }
                reported = true;
            }
            if infix { self.bump(); }
            let before = self.pos;
            self.parse_expr();
            if self.pos == before { break; }
        }
        reported
    }

    pub(super) fn missing_array_end(&mut self, items: usize) {
        if items == 1 && self.at(&TokKind::Semi) && self.previous_source_token().is_some_and(|t| t.kind != TokKind::Comma)
            && matches!(self.peek(1).kind, TokKind::Int(_) | TokKind::Ident(_)) && self.peek(2).kind == TokKind::RBrack
        {
            let sp = self.bump().span;
            self.diags.error("E010", sp, "array literals list each element. 'buf byte[32]' is zeroed. Fill 'a int[4]' \
                with 'for i..a.len: a[i]=-1'. For a vector of non-owning values, use 'vec.filled<T>(n, value)'");
            self.bump();
        }
        self.expect(&TokKind::RBrack, "`]`");
    }

    // Scan the whole line to distinguish a call from a catch tag with a payload.
    pub(super) fn arm_body_line(&mut self, start: usize, catch: bool) -> Option<usize> {
        use TokKind::*;
        let (hard, next) = (catch && self.peek(1).kind == Newline, &self.peek(start + 1).kind);
        let mut control = match &self.peek(start).kind {
            Trust | Match if hard => false,
            If | Elif | Else | While | For => true,
            Return | Fail | Break | Continue | Defer | LParen => false,
            Star if catch && matches!(next, Ident(_))
                && matches!(self.peek(start + 2).kind, Eq | PlusEq | MinusEq) => false,
            Ident(name) if catch => {
                if self.before_arm_body(start, hard) { return Option::None; }
                if matches!(next, Comma | Semi) || name == "_" && *next != Eq { return Option::None; }
                false
            }
            Ident(name) if name != "_" && matches!(next,
                LParen | As | Eq | ColonEq | Plus | Minus | Star | Slash | Pct) => false,
            Int(_) | Float(_) | Char(_) | Str(_) | FStr(_) | True | False | None if catch => false,
            Minus if catch && matches!(next, Int(_) | Float(_)) => false,
            _ => return Option::None,
        };
        let mut statement = hard && (control || matches!(self.peek(start).kind, Trust | Match | Return | Fail));
        let (mut i, mut depth) = (start, 0);
        while i - start < super::MAX_CHAIN as usize {
            let token = self.peek(i);
            let soft_nl = catch && i > start && depth == 0 && token.nl_before
                && !matches!(token.kind, Semi | Comma | RBrace | Eof | Dedent);
            match if soft_nl { &Newline } else { &token.kind } {
                LParen | LBrack | QLBrack => depth += 1,
                RParen | RBrack if depth > 0 => depth -= 1,
                Eq | ColonEq if catch && depth == 0 => statement = true,
                Catch if hard && depth == 0 => statement = true,
                Comma if depth > 0 => {}
                Newline | Semi | Comma | RBrace | Eof | Dedent => {
                    if control || depth > 0 || matches!(self.peek(i - 1).kind,
                        Plus | Minus | Star | Slash | Pct | Eq | ColonEq | As | Fail | Defer) { return Option::None; }
                    if catch && (soft_nl || token.kind == Newline) {
                        let next = &self.peek(i + usize::from(token.kind == Newline)).kind;
                        if matches!(next, Colon | LBrace | Pipe | As)
                            || i == start + 1 && *next == LParen { return Option::None; }
                    }
                    return Some(i);
                }
                Colon if control && (i > start + 1 || hard) && depth == 0 => control = false,
                DotDot | DotDotEq | Pipe | Match if hard && (statement || depth > 0) => {}
                LBrace if control && i > start + 1 && depth == 0 || catch && (statement || depth > 0) => {
                    let end = self.after_brace(i)?;
                    if end - start > super::MAX_CHAIN as usize { return Option::None; }
                    if hard && self.before_arm_body(end - 1, hard) { return Option::None; }
                    if !hard && (i..end).any(|j| self.peek(j).kind == Match) { return Option::None; }
                    control = false;
                    i = end;
                    continue;
                }
                RParen | RBrack | Colon | LBrace | FatArrow | DotDot | DotDotEq | Pipe | Match => return Option::None,
                _ => {}
            }
            i += 1;
        }
        Option::None
    }

    pub(super) fn recover_braced_arm(&mut self) -> bool {
        if self.brace_depth == 0 || !self.at(&TokKind::Colon) || self.peek(1).kind != TokKind::Newline { return false; }
        let mut end = 0;
        while let Some(i) = self.arm_body_line(if end == 0 { 2 } else { end + 1 }, false) {
            end = i;
            if self.peek(i).kind != TokKind::Newline { break; }
        }
        if end == 0 { return false; }
        self.diags.error("E016", self.cur().span, "inside a braced match, use '{ ... }' for a multi-line arm");
        self.prev_span = self.peek(end - 1).span;
        self.pos += end;
        true
    }

    pub(super) fn eat_empty_wild_arm(&mut self, pat: &crate::ast::Pattern) -> bool {
        if !matches!(pat, crate::ast::Pattern::Wild) || !self.at(&TokKind::Colon) { return false; }
        // Failed patterns also produce Wild. Offer a fix only for an actual empty underscore arm.
        if !self.previous_source_token().is_some_and(|t| matches!(&t.kind, TokKind::Ident(s) if s == "_")) { return false; }
        if self.brace_depth > 0 && self.peek(1).kind == TokKind::Newline {
            let delim = match self.peek(2).kind {
                TokKind::RBrace | TokKind::Comma | TokKind::Eof => 0,
                TokKind::Dot if matches!(self.peek(3).kind, TokKind::Ident(_)) => 4,
                TokKind::Ident(_) | TokKind::True | TokKind::False | TokKind::Char(_) | TokKind::Str(_)
                    | TokKind::Int(_) => 3,
                _ => return false,
            };
            if delim != 0 && !matches!(self.peek(delim).kind, TokKind::Colon | TokKind::FatArrow | TokKind::LBrace) {
                return false;
            }
        }
        let empty = (self.peek(1).kind == TokKind::Newline && self.peek(2).kind != TokKind::Indent)
            || matches!(self.peek(1).kind, TokKind::Dedent | TokKind::RBrace | TokKind::Comma | TokKind::Eof);
        if !empty { return false; }
        let csp = self.bump().span;
        self.diags.error_fix("E016", csp, "empty match arm requires '{}' (write '_: {}')",
            Fix { line: 0, at: csp.start as usize, old: ":".into(), new: ": {}".into() });
        true
    }

    pub(super) fn expected(&mut self, code: &'static str, what: &str) {
        self.diags.error(code, self.cur().span, format!("expected {what}, found {}", self.tok_desc()));
    }

    fn inline_handler_after_return(&self) -> Option<Span> {
        use crate::ast::{Expr, Stmt};
        // The same tokens can occur after a negated if condition. Check the parsed arm.
        let (Expr::Catch { arms, propagate: true, .. }, _) = self.arena.exprs.last()? else { return None };
        let [stmt] = arms.last()?.body.as_slice() else { return None };
        let (Stmt::Return(Some(_)), ret) = self.arena.get_stmt(*stmt) else { return None };
        let mut i = self.pos;
        let limit = i.saturating_sub(super::MAX_CHAIN as usize);
        while i > limit && matches!(self.tokens[i - 1].kind, TokKind::Ident(_)) {
            i -= 1;
            if i < 2 { return None; }
            let at = &self.tokens[i - 1];
            if at.kind == TokKind::Bang {
                let keyword = &self.tokens[i - 2];
                return (keyword.kind == TokKind::Return && keyword.span.start == ret.start
                    && keyword.span.file == ret.file
                    && !self.tokens[i - 1..=self.pos].iter().any(|t| t.nl_before)).then_some(at.span);
            }
            if at.kind != TokKind::Pipe { return None; }
            i -= 1;
        }
        None
    }

    pub(super) fn unexpected_token(&mut self, code: &'static str, context: &str) {
        let in_statement = code == "E010" && context == "in statement";
        if in_statement && self.at(&TokKind::Colon)
            && let Some(at) = self.inline_handler_after_return() {
            self.diags.error(code, at,
                "wrap the preceding bare 'return' in '{ return }' before the next inline error handler");
            return;
        }
        let desc = self.tok_desc();
        let hint = if code == "E012" && matches!(self.cur().kind, TokKind::If | TokKind::While | TokKind::For
            | TokKind::Return | TokKind::Fail | TokKind::Defer | TokKind::Match) {
            " (put statements inside a function)"
        } else if in_statement && self.at_ident() && !self.cur().ws_before
            && self.previous_source_token().is_some_and(|t| matches!(t.kind, TokKind::Str(_)))
            && matches!(self.peek(1).kind, TokKind::Str(_)) && !self.peek(1).ws_before
        {
            " (use 'r#\"...\"#' to keep double quotes inside the string)"
        } else if matches!(code, "E010" | "E012") {
            catch_group::unexpected_token_hint(self, in_statement).unwrap_or_default()
        } else { "" };
        self.diags.error(code, self.cur().span, format!("unexpected {desc} {context}{hint}"));
    }

    fn tok_desc(&self) -> std::borrow::Cow<'static, str> {
        self.cur().kind.description()
    }

    pub(super) fn recover_indent(&mut self) {
        let mut levels = 1u32;
        while levels > 0 && !self.at(&TokKind::Eof) {
            match self.bump().kind {
                TokKind::Indent => levels += 1,
                TokKind::Dedent => levels -= 1,
                _ => {}
            }
        }
    }

    pub(super) fn eat_is_none_habit(&mut self) -> Option<crate::ast::BinOp> {
        let TokKind::Ident(s) = &self.cur().kind else { return None };
        if s != "is" { return None; }
        let neg = match &self.peek(1).kind {
            TokKind::None => false,
            TokKind::Ident(n) if n == "not" && self.peek(2).kind == TokKind::None => true,
            _ => return None,
        };
        let sp = self.bump().span;
        if neg { self.bump(); }
        self.bump();
        self.diags.error("E010", sp, "use '== none' or '!= none' instead of 'is none'");
        Some(if neg { crate::ast::BinOp::Ne } else { crate::ast::BinOp::Eq })
    }

    pub(super) fn emit_braced_indent(&mut self, code: &'static str, colon: Span, branch: bool, fix: Option<Fix>) {
        let msg = if branch {
            "indented ':' blocks are not allowed inside '{ ... }'. Use '{ ... }' for the branch body"
        } else {
            "indented ':' blocks are not allowed inside '{ ... }', use '{ ... }' or move into a helper fn"
        };
        if let Some(edit) = fix {
            self.diags.error_fix(code, colon, msg, edit);
        } else {
            self.diags.error(code, colon, msg);
        }
    }

    pub(super) fn emit_missing_indent(&mut self, branch: bool, value: bool) {
        let msg = if self.brace_depth > 0 {
            "expected indented block (indented ':' blocks are not allowed inside '{ ... }', \
                use '{ ... }' or move into a helper fn)"
        } else if branch && !value && matches!(self.cur().kind, TokKind::Else | TokKind::Elif) {
            "expected indented block. If no value is required, replace ':' with '{}'"
        } else {
            "expected indented block"
        };
        self.diags.error("E016", self.cur().span, msg);
    }

    // An invalid statement in a record can be the first sign of a missing nested handler colon.
    // Look back only on error and stop at the innermost delimiter.
    fn nested_handler_tags(&self) -> Option<String> {
        if !self.in_inline_arm || !self.in_call_arg { return None; }
        let mut depth = 0;
        let limit = self.pos.saturating_sub(super::MAX_CHAIN as usize);
        for open in (limit..self.pos).rev() {
            match self.tokens[open].kind {
                TokKind::RBrace | TokKind::RParen | TokKind::RBrack => depth += 1,
                TokKind::LBrace | TokKind::LParen | TokKind::LBrack | TokKind::QLBrack if depth > 0 => depth -= 1,
                TokKind::LParen | TokKind::LBrack | TokKind::QLBrack => return None,
                TokKind::LBrace => {
                    let mut i = open;
                    while i >= limit + 3 && matches!(self.tokens[i - 1].kind, TokKind::Ident(_)) {
                        i -= 2;
                        if self.tokens[i].kind == TokKind::Pipe { continue; }
                        if self.tokens[i].kind != TokKind::Bang || self.tokens[i - 1].kind != TokKind::RParen {
                            return None;
                        }
                        let mut tags = String::new();
                        for t in &self.tokens[i + 1..open] {
                            if let TokKind::Ident(s) = &t.kind { tags.push_str(s); } else { tags.push('|'); }
                        }
                        return Some(tags);
                    }
                    return None;
                }
                _ => {}
            }
        }
        None
    }

    pub(super) fn unexpected_expr(&mut self, start: Span) {
        let (sp, desc) = (self.cur().span, self.tok_desc());
        let in_br = self.brace_depth > 0;
        let (msg, skip_ind, skip_col) = if matches!(self.cur().kind, TokKind::Fail | TokKind::Return)
            && let Some(tags) = self.nested_handler_tags() {
            (format!("expected expression, found {desc} (use '!{tags}: {{ ... }}' for a nested handler)"), false, false)
        } else {
            match self.cur().kind {
                TokKind::Pub => ("'pub' is reserved. Use a different name".into(), false, false),
                TokKind::Colon if in_br => (
                    "expected expression, found ':' (indented ':' blocks are not allowed inside '{ ... }', \
                        use '{ ... }' or move into a helper fn)".into(),
                    false, false,
                ),
                TokKind::Else | TokKind::Elif if in_br => (
                    format!("expected expression, found {desc} (use 'if c {{ ... }} else {{ ... }}' inside '{{ ... }}' \
                        or move into a helper fn)"),
                    false, true,
                ),
                TokKind::Newline => (
                    "expected expression, found newline (wrap multi-line expressions in '( ... )')".into(),
                    true, false,
                ),
                TokKind::Indent if self.peek(1).kind == TokKind::AndAnd => {
                    self.diags.error("E010", self.peek(1).span,
                        "expected an expression before '&&'. If this continues the previous line, \
                         wrap the whole expression in parentheses");
                    self.bump();
                    self.recover_indent();
                    return;
                }
                TokKind::Indent if !in_br && self.peek(1).kind == TokKind::Elif => (
                    "unexpected indentation before 'elif'. Align it with the line that starts the 'if'".into(),
                    true, false,
                ),
                TokKind::Indent => (
                    "expected expression, found unexpected indentation \
                        (wrap multi-line expressions in '( ... )')".into(),
                    true, false,
                ),
                _ => (format!("expected expression, found {desc}"), false, false),
            }
        };
        let msg = catch_group::mixed_catch_group(self)
            .map_or(msg, |hint| format!("expected expression, found {desc}{hint}"));
        self.diags.error("E010", if sp.start != 0 || sp.end != 0 { sp } else { start }, msg);
        let was_ind = self.cur().kind == TokKind::Indent;
        self.bump();
        if skip_col { let _ = self.eat(&TokKind::Colon); }
        if was_ind || (skip_ind && self.eat(&TokKind::Indent)) { self.recover_indent(); }
    }
}
