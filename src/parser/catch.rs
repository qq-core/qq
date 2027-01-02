use super::Parser;
use crate::ast::{CatchArm, Expr, ExprId, Stmt, StmtId};
use crate::lexer::{TokKind, lex_at};
use crate::span::{Fix, Span};

impl Parser<'_> {
    fn nested_empty_arm_has_sibling(&self, open: usize) -> bool {
        if self.peek(open).kind != TokKind::LBrace || self.peek(open + 1).kind != TokKind::RBrace { return false; }
        let mut i = open + 2;
        while matches!(self.peek(i).kind, TokKind::Newline | TokKind::Semi | TokKind::Comma | TokKind::Doc(_)) { i += 1; }
        !matches!(self.peek(i).kind, TokKind::RBrace | TokKind::Dedent | TokKind::Eof)
    }

    pub(super) fn end_payload(&mut self) {
        if self.at(&TokKind::Comma) {
            self.diags.error("E010", self.cur().span, "an error tag carries one payload, use a tuple for multiple values");
            let mut depth = 0;
            while !self.at_stmt_end() {
                match self.cur().kind {
                    TokKind::LParen => depth += 1,
                    TokKind::RParen if depth == 0 => break,
                    TokKind::RParen => depth -= 1,
                    _ => {}
                }
                self.bump();
            }
            self.eat(&TokKind::RParen);
        } else { self.expect(&TokKind::RParen, "`)`"); }
    }

    pub(super) fn fail_term(&mut self) -> (String, Option<ExprId>) {
        let explicit = self.eat(&TokKind::Fail);
        if !explicit && !self.in_inline_if() && self.previous_source_token().is_some_and(|t| t.kind == TokKind::Else)
            && self.at_ident() && self.peek(1).kind == TokKind::Dot
            && matches!(self.peek(2).kind, TokKind::Ident(_) | TokKind::Int(_))
            && (0..=2).all(|i| !self.peek(i).nl_before)
        {
            self.diags.error("E010", self.prev_span,
                "use '??' for an optional fallback value, as in 'opt ?? fallback'");
            self.parse_expr();
            return (String::new(), None);
        }
        let (tag, span) = if explicit && self.at(&TokKind::LParen) {
            let message = "write 'fail tag(value)' to return an error. Use a different name for a function";
            self.diags.error("E011", self.cur().span, message);
            (String::new(), self.cur().span)
        } else {
            self.expect_ident("error tag")
        };
        if !self.eat(&TokKind::LParen) { return (tag, None); }
        let opener = self.prev_span;
        if self.eat(&TokKind::RParen) {
            if explicit && tag.is_empty() { return (tag, None); }
            let message = if explicit {
                "expected a payload inside '()'. Omit '()' for an error without a payload"
            } else {
                "omit '()' for an error without a payload, or write 'else fail tag(value)'"
            };
            self.diags.error("E010", opener, message);
            return (tag, None);
        }
        if !explicit {
            self.diags.error_fix("E018", span, "a guard with a payload requires 'else fail tag(value)'",
                Fix { line: 0, at: span.start as usize, old: String::new(), new: "fail ".into() });
        }
        let e = self.with_delim(false, false, Self::parse_expr);
        self.end_payload();
        (tag, Some(e))
    }

    pub(super) fn finish_failure(&mut self, stmt: Stmt, span: Span, value: Option<ExprId>) -> StmtId {
        let id = self.stmt(stmt, span);
        if let Some(e) = value { self.arena.fail_payloads.insert(id, e); }
        id
    }

    pub(super) fn parse_failure(&mut self, start: Span) -> StmtId {
        let (tag, value) = self.fail_term();
        self.finish_failure(Stmt::Fail(tag), start, value)
    }

    pub(super) fn at_inline_catch(&self, i: usize) -> bool {
        !self.no_inline_catch && self.peek(i).kind == TokKind::Bang && self.catch_head(i + 1, true)
    }

    fn catch_head(&self, mut i: usize, inline: bool) -> bool {
        let mut payload = false;
        let mut malformed = false;
        let mut count = 0;
        while matches!(self.peek(i).kind, TokKind::Ident(_)) {
            i += 1;
            count += 1;
            if self.peek(i).kind == TokKind::LParen {
                payload = true;
                i += 1;
                let named = matches!(self.peek(i).kind, TokKind::Ident(_));
                let at = i + usize::from(named);
                if named && self.peek(at).kind == TokKind::RParen {
                    i = at + 1;
                } else {
                    // A keyword catch can also have an ordinary fallback call.
                    if !inline { return false; }
                    if matches!(self.peek(at).kind, TokKind::Eof | TokKind::Newline) { return true; }
                    // At module layout, the same spelling can start a fallible declaration.
                    if self.brace_depth == 0 && self.format_tail.is_none() { return false; }
                    let Some(close) = self.catch_binding_close(at, false) else { return false };
                    i = close + 1;
                    malformed = true;
                }
            }
            if self.peek(i).kind == TokKind::Pipe && (inline || payload) { i += 1; continue; }
            let grouped = count > 1;
            let bound = self.peek(i).kind == TokKind::As && matches!(self.peek(i + 1).kind, TokKind::Ident(_));
            if bound { i += 2; }
            return match self.peek(i).kind {
                TokKind::Colon => !malformed || self.brace_depth > 0,
                // A valid format still belongs to a fallback call in `read() catch fallback(n):x`.
                TokKind::Newline if payload || inline && (grouped || bound) => self.format_tail.is_some_and(|(tail, at)| {
                    at == self.peek(i).span.start as usize && (inline || !super::fstr::valid_suffix(tail))
                }),
                // In a comma-free call, `1 !a|b {3}` can be three arguments.
                TokKind::LBrace if inline && !payload => (count == 1 || bound || !self.in_call_arg)
                    && (!self.in_inline_arm || !self.in_call_arg) && self.peek(i).ws_before
                    && (!self.in_inline_arm || self.nested_empty_arm_has_sibling(i)),
                _ => false,
            };
        }
        false
    }

    fn catch_binding_close(&self, mut i: usize, recover: bool) -> Option<usize> {
        let (mut nested, mut brackets, mut crossed_delimiter) = (0, 0, false);
        loop {
            match self.peek(i).kind {
                TokKind::RParen if nested == 0 => {
                    // When recovery crossed a delimiter, require the rest of the arm head.
                    let arm_head = matches!(self.peek(i + 1).kind, TokKind::Colon | TokKind::LBrace | TokKind::As | TokKind::Pipe);
                    return (brackets == 0 && (!crossed_delimiter || arm_head)).then_some(i);
                }
                TokKind::LParen => nested += 1,
                TokKind::RParen => nested -= 1,
                TokKind::Colon if recover => crossed_delimiter = true,
                TokKind::LBrack | TokKind::QLBrack if recover => {
                    brackets += 1;
                    crossed_delimiter = true;
                }
                TokKind::RBrack if recover && brackets != 0 => brackets -= 1,
                TokKind::Eof | TokKind::Newline | TokKind::Indent | TokKind::Dedent | TokKind::Semi
                | TokKind::Colon | TokKind::LBrace | TokKind::RBrace | TokKind::LBrack | TokKind::QLBrack | TokKind::RBrack
                | TokKind::FatArrow => return None,
                _ => {}
            }
            i += 1;
        }
    }

    fn catch_payload_binding(&mut self, tag: &str, malformed: &mut bool) -> Option<Option<String>> {
        let open = self.prev_span;
        let named = self.at_ident();
        let at = usize::from(named);
        if named && self.peek(at).kind == TokKind::RParen {
            let (name, span) = self.expect_ident("payload binding name");
            self.bump();
            if tag == "_" {
                self.diags.error("E116", span, "write '_' without parentheses in a catch-all arm");
                *malformed = true;
                return Some(None);
            }
            return Some((name != "_").then_some(name));
        }
        if let Some(close) = self.catch_binding_close(at, true) {
            let (site, msg) = if close == 0 {
                (open, "omit '()' to ignore the payload, or write '(name)' to bind it")
            } else if named && self.peek(at).kind == TokKind::Colon {
                (self.peek(at).span, "the payload binding type is inferred. Write '(name)' without a type")
            } else {
                (self.peek(at).span, "bind the payload to one name (unpack a tuple in the handler body)")
            };
            self.diags.error("E010", site, msg);
            for _ in 0..=close { self.bump(); }
            *malformed = true;
            return Some(None);
        }
        if named {
            let name = self.bump().span;
            self.diags.error("E010", name, "expected ')' after the payload binding");
        } else {
            self.diags.error("E010", open, "expected a payload binding name followed by '):'");
        }
        None
    }

    fn eat_catch_tag_bang(&mut self) -> bool {
        if !self.at(&TokKind::Bang) || !matches!(self.peek(1).kind, TokKind::Ident(_)) { return false; }
        let mut i = 2;
        if self.peek(i).kind == TokKind::LParen {
            if !matches!(self.peek(i + 1).kind, TokKind::Ident(_)) || self.peek(i + 2).kind != TokKind::RParen {
                return false;
            }
            i += 3;
        }
        if self.peek(i).kind == TokKind::As && matches!(self.peek(i + 1).kind, TokKind::Ident(_)) { i += 2; }
        if !matches!(self.peek(i).kind, TokKind::Colon | TokKind::LBrace | TokKind::Pipe) { return false; }
        let span = self.bump().span;
        let msg = "omit '!' before an error tag inside 'catch'";
        if span.end == self.cur().span.start {
            self.diags.error_fix("E010", span, msg,
                Fix { line: 0, at: span.start as usize, old: "!".into(), new: String::new() });
        } else {
            self.diags.error("E010", span, msg);
        }
        true
    }

    fn catch_arm(&mut self) -> Option<CatchArm> {
        let mut arm = CatchArm { tags: Vec::new(), bind: None, is_payload: false, body: Vec::new() };
        let (mut wildcard, mut malformed) = (false, false);
        while self.at_ident() || self.eat_catch_tag_bang() {
            let (tag, span) = self.expect_ident("error tag");
            let name = if self.eat(&TokKind::LParen) {
                self.catch_payload_binding(&tag, &mut malformed)?
            } else { None };
            if tag == "_" {
                if !wildcard && (!arm.tags.is_empty() || self.at(&TokKind::Pipe)) {
                    self.diags.error("E010", span, "wildcard '_' must stand alone in a catch arm");
                }
                wildcard = true;
                arm.tags.clear();
            } else if !wildcard {
                if arm.tags.is_empty() {
                    arm.is_payload = name.is_some();
                    arm.bind = name;
                } else if !malformed && arm.bind != name {
                    self.diags.error("E116", span, "every grouped tag must bind the same payload name");
                    malformed = true;
                }
                arm.tags.push(tag);
            }
            if !self.eat(&TokKind::Pipe) { break; }
            if !self.at_ident() && !self.eat_catch_tag_bang() { self.expect_ident("error tag"); break; }
        }
        if self.eat(&TokKind::As) {
            let (name, at) = self.expect_ident("error tag binding name");
            if arm.is_payload {
                if !malformed && !wildcard { self.diags.error("E116", at, "choose a payload binding or an 'as' tag binding"); }
            } else if name != "_" { arm.bind = Some(name); }
        }
        Some(arm)
    }

    pub(super) fn empty_parentheses(&mut self, handler: bool) -> Span {
        let span = self.bump().span;
        self.bump();
        let msg = if handler {
            "empty parentheses do not yield a value. Use '{}' if discarding the call result, or provide a fallback value"
        } else { "expected an expression inside '()'" };
        self.diags.error("E010", span, msg);
        span
    }

    fn recover_empty_handler(&mut self, open: usize, chained: bool) -> bool {
        if self.peek(open).kind != TokKind::LParen || self.peek(open + 1).kind != TokKind::RParen { return false; }
        let ends = match self.peek(open + 2).kind {
            TokKind::Newline | TokKind::Eof | TokKind::Dedent | TokKind::Semi | TokKind::Comma
                | TokKind::RBrace | TokKind::RParen | TokKind::RBrack => true,
            TokKind::Bang if chained => self.catch_head(open + 3, true),
            _ => false,
        };
        if !ends { return false; }
        if open != 0 { self.bump(); }
        self.empty_parentheses(true);
        true
    }

    fn parse_catch_block(&mut self, chained: bool) -> Vec<StmtId> {
        if self.at(&TokKind::Colon) && self.recover_empty_handler(1, chained) { return Vec::new(); }
        if self.at(&TokKind::Colon) && self.peek(1).kind == TokKind::LBrace { self.bump(); }
        self.parse_block()
    }

    // Inside a list, a newline after a colon need not produce an indent token.
    // Wait until the list parser confirms that the next line is another item.
    pub(super) fn note_list_body(&mut self, colon: usize) {
        if self.list_body.0 == self.pos || self.pos <= colon + 1 || !self.cur().nl_before { return; }
        let first = &self.tokens[colon + 1];
        if self.tokens[colon].kind == TokKind::Colon && first.nl_before && first.kind != TokKind::LBrace {
            self.list_body = (self.pos, colon);
        }
    }

    pub(super) fn check_list_item(&mut self) {
        let (end, colon) = self.list_body;
        if self.pos == end && end != 0 {
            self.diags.error("E010", self.tokens[colon].span,
                "ambiguous multiline body in a list, use '{ ... }' for multiple statements or ',' before the next item");
        }
    }

    // Recovery can skip partial lines. Only wrap complete, aligned statements
    // ending in a literal, return or loop exit. A leading minus can extend an expression.
    fn braced_catch_fix(&self, end: usize) -> Option<Fix> {
        use TokKind::*;
        let source = self.source?;
        if self.tokens.last()?.span.start as usize != source.src.len() { return Option::None; }
        let pad = |s: Span| {
            let (line, col) = source.line_byte_col(s.start);
            let indent = source.line_text(line).get(..col - 1)?;
            indent.bytes().all(|c| matches!(c, b' ' | b'\t')).then_some(indent)
        };
        let mut at = self.pos.checked_sub(1)?;
        if at >= 3 && self.tokens[at].kind == RParen && matches!(self.tokens[at - 1].kind, Ident(_))
            && self.tokens[at - 2].kind == LParen { at -= 3; }
        let tag = &self.tokens[at];
        let colon = self.cur().span;
        let prev = self.tokens[..at].iter().rfind(|t| t.kind != Newline)?;
        if !matches!(tag.kind, Ident(_)) || source.line_number(tag.span.start) != source.line_number(colon.start)
            || matches!(prev.kind, As | Pipe)
        { return Option::None; }
        let header = pad(tag.span)?;
        let mut i = 1 + usize::from(self.peek(1).kind == Newline);
        let body = pad(self.peek(i).span)?;
        let mut from = colon.end as usize;
        let mut inner = String::new();
        if body.len() <= header.len() || !body.starts_with(header) { return Option::None; }
        loop {
            let first = self.peek(i);
            if pad(first.span)? != body { return Option::None; }
            if matches!(first.kind, Break | Continue) { i += 1; break; }
            if first.kind == If {
                let (next, lo, hi) = self.catch_guard(i, end, body)?;
                if lo != hi {
                    inner.push_str(source.src.get(from..lo)?);
                    inner.push(' ');
                    from = hi;
                }
                i = next + usize::from(self.peek(next).kind == Newline);
                continue;
            }
            let assignment = matches!(first.kind, Ident(_)) && self.peek(i + 1).kind == Eq;
            if matches!(first.kind, Ident(_)) && !assignment {
                i += 1;
                while self.peek(i).kind == Dot && matches!(self.peek(i + 1).kind, Ident(_)) { i += 2; }
                if self.peek(i).kind != LParen { return Option::None; }
                i += 1;
                if matches!(self.peek(i).kind, Ident(_) | Str(_)) { i += 1; }
                if self.peek(i).kind != RParen || i + 1 >= end
                    || source.line_number(first.span.start) != source.line_number(self.peek(i).span.start)
                { return Option::None; }
                i += 1 + usize::from(self.peek(i + 1).kind == Newline);
                continue;
            }
            if first.kind == Return { i += 1; }
            if assignment { i += 2; }
            let value = self.peek(i);
            if !matches!(value.kind, Int(_) | Float(_) | Char(_) | True | False | None)
                || source.line_number(first.span.start) != source.line_number(value.span.start)
            { return Option::None; }
            i += 1;
            if !assignment { break; }
            if i >= end { return Option::None; }
            i += usize::from(self.peek(i).kind == Newline);
        }
        if i != end { return Option::None; }
        let next = end + usize::from(self.peek(end).kind == Newline);
        let edge = self.peek(next);
        let indent = pad(edge.span)?;
        match edge.kind {
            Ident(_) if indent == header && self.peek(next + 1).kind == Colon
                && source.line_number(edge.span.start) == source.line_number(self.peek(next + 1).span.start) => {}
            RBrace if indent.len() < header.len() && header.starts_with(indent) => {}
            _ => return Option::None,
        }
        // Leave the last line break in place, keeping its comment inside the arm.
        let at = colon.end as usize;
        let last = self.peek(end - 1).span.end as usize;
        let tail = source.src.get(last..edge.span.start as usize)?;
        let stop = last + tail.find('\n')?;
        let old = source.src.get(at..stop)?;
        let (old, nl) = old.strip_suffix('\r').map_or((old, "\n"), |s| (s, "\r\n"));
        let new = format!(" {{{inner}{}{nl}{header}}}", source.src.get(from..at + old.len())?);
        Some(Fix { line: 0, at, old: old.into(), new })
    }

    // Keep a sibling tag or the outer closing brace out of the recovered body.
    pub(super) fn before_arm_body(&self, i: usize, hard: bool) -> bool {
        let Some(file) = self.source else { return false };
        let first = 1 + usize::from(hard);
        let col = |j| file.line_byte_col(self.peek(j).span.start).1;
        i > first && col(i) < col(first)
    }

    fn recover_braced_catch_arm(&mut self) -> bool {
        use TokKind::*;
        if !self.at(&Colon) { return false; }
        let hard_nl = self.peek(1).kind == Newline;
        if !hard_nl && !self.peek(1).nl_before { return false; }
        let (mut start, mut end) = (if hard_nl { 2 } else { 1 }, 0);
        while let Some(i) = self.arm_body_line(start, true) {
            end = i;
            let token = self.peek(i);
            start = match token.kind {
                Newline => i + 1,
                Semi | Comma | RBrace | Eof | Dedent => break,
                _ if token.nl_before => i,
                _ => break,
            };
        }
        if end == 0 { return false; }
        let code = if hard_nl { "E016" } else { "E010" };
        let msg = "inside a braced catch, write 'tag: { ... }' for a multi-line arm";
        if let Some(fix) = self.braced_catch_fix(end) {
            self.diags.error_fix(code, self.cur().span, msg, fix);
        } else {
            self.diags.error(code, self.cur().span, msg);
        }
        self.prev_span = self.peek(end - 1).span;
        self.pos += end;
        true
    }

    pub(super) fn parse_catch_arms(&mut self) -> Vec<CatchArm> {
        let braced = self.at(&TokKind::LBrace);
        let colon = self.at(&TokKind::Colon);
        let head = if (braced || colon) && self.peek(1).kind == TokKind::Newline {
            if braced { 2 } else if self.peek(2).kind == TokKind::Indent { 3 } else { 1 }
        } else { 1 };
        if (braced || colon) && self.peek(head).kind == TokKind::Return {
            self.diags.error("E010", self.cur().span, "write 'catch return' without braces or a colon, as in 'catch return 0'");
            if colon && head == 1 { self.bump(); }
        } else if braced && matches!(self.peek(head).kind, TokKind::Ident(_))
            && self.peek(head + 1).kind == TokKind::Dot && matches!(self.peek(head + 2).kind, TokKind::Ident(_))
            && self.peek(head + 3).kind == TokKind::LParen
        {
            self.diags.error("E010", self.cur().span, "a braced catch needs an error tag. Use 'catch { _: ... }' to handle every error");
        } else if braced || colon && self.peek(1).kind == TokKind::Newline {
            return self.parse_framed(super::MATCH_OPTS, |p| {
                let mut arm = p.catch_arm()?;
                if !(braced && p.recover_braced_catch_arm()) { arm.body = p.parse_catch_block(false); }
                Some(arm)
            });
        }
        // In `xs[f() catch lo | mask:end]`, the pipe belongs to the fallback expression.
        let mut colon = None;
        let mut arm = if self.at_ident() && self.catch_head(0, false) {
            let Some(mut arm) = self.catch_arm() else { return Vec::new() };
            if let Some(body) = self.format_body() {
                arm.body = body;
                return vec![arm];
            }
            colon = Some(self.pos);
            arm
        } else { CatchArm { tags: Vec::new(), bind: None, is_payload: false, body: Vec::new() } };
        let pv = self.val_end(); self.set_val_end(0);
        arm.body = self.with_flags(false, false, |p| {
            if p.at(&TokKind::Colon) && p.peek(1).kind == TokKind::Newline { return p.parse_block(); }
            if colon.is_some() { p.bump(); }
            if p.recover_empty_handler(0, false) { return Vec::new(); }
            if p.at(&TokKind::LBrace) { p.with_brace(Self::parse_block) } else { vec![p.parse_stmt()] }
        });
        self.set_val_end(pv);
        if let Some(i) = colon { self.note_list_body(i); }
        vec![arm]
    }

    fn format_body(&mut self) -> Option<Vec<StmtId>> {
        if !self.at(&TokKind::Newline) { return None; }
        let (tail, at) = self.format_tail.take()?;
        let start = self.cur().span;
        let tokens = lex_at(start.file, tail, at, self.diags);
        let mut sub = self.interpolation(&tokens, start);
        let body = sub.parse_block();
        if !matches!(sub.cur().kind, TokKind::Eof | TokKind::Newline) {
            sub.diags.error("E010", sub.cur().span, "unexpected trailing tokens in f-string interpolation");
        }
        Some(body)
    }

    pub(super) fn parse_inline_catch(&mut self, inner: ExprId, start: Span) -> (ExprId, bool) {
        let (mut arms, mut indented) = (Vec::new(), false);
        while self.at_inline_catch(0) {
            self.bump();
            let Some(mut arm) = self.catch_arm() else { break };
            let outer = std::mem::replace(&mut self.in_inline_arm, true);
            if outer && !self.in_call_arg && self.nested_empty_arm_has_sibling(0) {
                self.diags.error("E010", self.cur().span,
                    "nested braced error handlers require ':' before '{ ... }' (use '!tag: { ... }')");
            }
            self.no_inline_catch = true;
            indented = self.at(&TokKind::Colon) && self.peek(1).kind == TokKind::Newline && self.peek(2).kind == TokKind::Indent;
            arm.body = self.format_body().unwrap_or_else(|| self.parse_catch_block(true));
            self.no_inline_catch = false;
            self.in_inline_arm = outer;
            arms.push(arm);
        }
        // The arm consumes its dedent. Leave a following '(' to the statement parser.
        let new_statement = indented && self.at(&TokKind::LParen) && self.previous_source_token().is_some_and(|t| t.kind == TokKind::Dedent);
        (self.expr(Expr::Catch { inner, arms, propagate: true }, start), new_statement)
    }
}
