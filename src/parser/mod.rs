mod assignment;
mod catch;
mod cond;
mod decl;
mod expr;
mod fstr;
mod hints;
mod let_else;
mod module;
mod move_closure;
pub use module::parse_module;
pub(crate) use module::parse_module_with_source;
mod stmt;
use std::sync::Arc;
use crate::ast::{Arena, ArrayLen, ErrSetExpr, Expr, ExprId, Stmt, StmtId, TypeExpr};
use crate::lexer::{TokKind, Token, token::EOF_TOKEN};
use crate::span::{DiagBag, Fix, Span};
use crate::types::is_scalar_type_name;
mod expr_layout;
mod frame;

pub(super) const MAX_NEST: u32 = 512;
pub(super) const MAX_CHAIN: u32 = 256;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum BlockMode { SingleInline, MultiInline }

#[derive(Clone, Copy, PartialEq, Eq)]
enum TypePosition { Ordinary, CallableReturn, DeclarationReturn }

#[derive(Clone, Copy)]
pub(super) struct FrameOpts {
    pub(super) mode: BlockMode,
    pub(super) allow_comma: bool,
    pub(super) require_delim: bool,
    pub(super) require_indent: bool,
    pub(super) val_block: bool,
    pub(super) if_branch: bool,
    pub(super) fn_body: bool,
    pub(super) branch_header: Option<usize>,
}

impl FrameOpts {
    const fn new(mode: BlockMode, allow_comma: bool, require_delim: bool, require_indent: bool, val_block: bool, if_branch: bool) -> Self {
        Self { mode, allow_comma, require_delim, require_indent, val_block, if_branch, fn_body: false, branch_header: None }
    }
}

pub(super) const BLOCK_OPTS: FrameOpts = FrameOpts::new(BlockMode::SingleInline, false, true, true, false, false);
pub(super) const VAL_BLOCK_OPTS: FrameOpts = FrameOpts::new(BlockMode::SingleInline, false, true, true, true, false);
pub(super) const IF_BLOCK_OPTS: FrameOpts = FrameOpts::new(BlockMode::SingleInline, false, true, true, false, true);
pub(super) const IF_VAL_OPTS: FrameOpts = FrameOpts::new(BlockMode::SingleInline, false, true, true, true, true);
pub(super) const ITEMS_OPTS: FrameOpts = FrameOpts::new(BlockMode::MultiInline, true, false, false, false, false);
pub(super) const MATCH_OPTS: FrameOpts = FrameOpts::new(BlockMode::SingleInline, true, true, true, false, false);

pub struct Parser<'a> {
    source: Option<&'a crate::span::SourceFile>,
    branch_pairs: Vec<usize>,
    pub(super) format_tail: Option<(&'a str, usize)>,
    literal_sources: &'a [fstr::LiteralSource<'a>],
    pub(super) tokens: &'a [Token],
    pub(super) pos: usize,
    pub(super) prev_span: Span,
    list_body: (usize, usize),
    pub(super) no_inline_catch: bool,
    pub(super) in_inline_arm: bool,
    pub(super) stop_at_as: bool,
    pub(super) in_call_arg: bool,
    pub(super) in_list_item: bool,
    pub(super) spaced_record: bool,
    pub(super) in_brace: bool, // permits semicolons, including in inline value arms
    pub(super) brace_depth: u32, statement_line: expr_layout::StatementLine,
    bounded_annotation: bool,
    pub(super) brace_close: Vec<u32>,
    scalar_receivers: Option<Vec<(&'a str, &'a str)>>,
    // A generic closer may leave part of the current source token unconsumed.
    type_tail: Option<Token>,
    inline_if: bool,
    value_end: u8,
    pub(super) depth: u32,
    pub arena: &'a mut Arena,
    pub diags: &'a mut DiagBag,
}

/// Restoring a speculative parse must also discard its type annotations.
struct Mark {
    list_body: (usize, usize),
    pos: usize,
    prev_span: Span,
    diags_len: usize,
    type_tail: Option<Token>,
    inline_if: bool,
    value_end: u8,
    depth: u32,
    has_payload_type: bool,
    callable_sites_len: usize,
}

pub(crate) fn is_upper_ident(s: &str) -> bool {
    let b = s.as_bytes();
    b.first().is_some_and(u8::is_ascii_uppercase) || (b.first() == Some(&b'_') && b.get(1).is_some_and(u8::is_ascii_uppercase))
}

impl Parser<'_> {
    fn save(&self) -> Mark {
        Mark {
            list_body: self.list_body,
            pos: self.pos,
            prev_span: self.prev_span,
            diags_len: self.diags.items.len(),
            type_tail: self.type_tail.clone(),
            inline_if: self.inline_if,
            value_end: self.value_end,
            depth: self.depth,
            has_payload_type: self.arena.has_payload_type,
            callable_sites_len: self.arena.callable_sites.len(),
        }
    }

    fn restore(&mut self, m: Mark) {
        self.list_body = m.list_body;
        self.pos = m.pos;
        self.prev_span = m.prev_span;
        self.type_tail = m.type_tail;
        self.inline_if = m.inline_if;
        self.value_end = m.value_end;
        self.depth = m.depth;
        self.arena.has_payload_type = m.has_payload_type;
        self.arena.callable_sites.truncate(m.callable_sites_len);
        self.diags.items.truncate(m.diags_len);
    }

    pub(super) fn in_inline_if(&self) -> bool { self.inline_if }
    pub(super) fn set_in_inline_if(&mut self, v: bool) { self.inline_if = v; }
    pub(super) fn val_end(&self) -> u8 { self.value_end }
    pub(super) fn set_val_end(&mut self, v: u8) { self.value_end = v; }

    pub(super) fn cur(&self) -> &Token { self.peek(0) }
    pub(super) fn peek(&self, off: usize) -> &Token {
        if off == 0 && let Some(tail) = &self.type_tail { return tail; }
        self.tokens.get(self.pos.saturating_add(off)).unwrap_or(&EOF_TOKEN)
    }
    // A partial closer has no separate source token for its logical predecessor.
    fn previous_source_token(&self) -> Option<&Token> {
        if self.type_tail.is_some() { return None; }
        self.tokens.get(self.pos.checked_sub(1)?)
    }
    pub(super) fn at(&self, k: &TokKind) -> bool { &self.cur().kind == k }
    fn at_dot_record(&self) -> bool { self.at(&TokKind::Dot) && self.peek(1).kind == TokKind::LBrace && !self.peek(1).ws_before }
    pub(super) fn at_ident(&self) -> bool { matches!(self.cur().kind, TokKind::Ident(_)) }
    pub(super) fn at_member_ident(&self) -> bool { matches!(self.cur().kind, TokKind::Ident(_) | TokKind::Type) }
    pub(super) fn expect_member_ident(&mut self, what: &str) -> (String, Span) {
        match self.cur().kind {
            TokKind::Type => return ("type".into(), self.bump().span),
            TokKind::Fail => return self.recover_fail_name(),
            _ => {}
        }
        self.expect_ident(what)
    }

    fn depth_limit(&mut self, message: impl Into<String>) -> bool {
        if self.pos < self.tokens.len() { self.diags.error("E020", self.cur().span, message); }
        self.type_tail = None;
        self.pos = self.tokens.len();
        false
    }

    pub(super) fn enter_nest(&mut self) -> bool {
        if self.depth >= MAX_NEST { return self.depth_limit(format!("nesting depth exceeds maximum of {MAX_NEST}")); }
        self.depth += 1; true
    }

    pub(super) fn step_chain(&mut self, steps: &mut u32) -> bool {
        if *steps >= MAX_CHAIN || self.depth >= MAX_NEST {
            return self.depth_limit("expression nesting depth exceeds limit");
        }
        *steps += 1; self.depth += 1; true
    }

    pub(super) fn span_from(&self, start: Span) -> Span {
        if self.prev_span.file == start.file {
            Span { file: start.file, start: start.start, end: start.end.max(self.prev_span.end) }
        } else {
            start
        }
    }

    pub(super) fn expr(&mut self, e: Expr, start: Span) -> ExprId {
        let sp = self.span_from(start);
        self.arena.expr(e, sp)
    }

    pub(super) fn stmt(&mut self, s: Stmt, start: Span) -> StmtId {
        let sp = self.span_from(start);
        self.arena.stmt(s, sp)
    }

    pub(super) fn bump(&mut self) -> Token {
        let t = self.type_tail.take().unwrap_or_else(|| self.tokens.get(self.pos).unwrap_or(&EOF_TOKEN).clone());
        self.prev_span = t.span;
        if !matches!(t.kind, TokKind::Eof) { self.pos += 1; }
        t
    }

    pub(super) fn eat(&mut self, k: &TokKind) -> bool {
        if self.at(k) { self.bump(); true } else { false }
    }

    pub(super) fn expect(&mut self, k: &TokKind, what: &str) -> Span {
        if self.eat(k) { self.prev_span } else {
            if *k == TokKind::RParen && self.recover_bool_words() && self.eat(k) { return self.prev_span; }
            let sp = self.cur().span;
            if self.pos >= self.tokens.len() && self.diags.items.last().is_some_and(|d| d.code == "E020") { return sp; }
            self.expected("E010", what);
            sp
        }
    }

    pub(super) fn expect_ident(&mut self, what: &str) -> (String, Span) {
        if let TokKind::Ident(s) = &self.cur().kind { let s = s.clone(); (s, self.bump().span) }
        else { let sp = self.cur().span; self.expected("E011", what); (String::new(), sp) }
    }

    pub(super) fn skip_nl(&mut self) { while matches!(self.cur().kind, TokKind::Newline | TokKind::Semi) { self.bump(); } }
    pub(super) fn skip_nl_and_docs(&mut self) { while matches!(self.cur().kind, TokKind::Newline | TokKind::Semi | TokKind::Doc(_)) { self.bump(); } }

    pub(super) fn collect_docs(&mut self) -> String {
        let mut lines = Vec::new();
        loop {
            self.skip_nl();
            if let TokKind::Doc(s) = &self.cur().kind { lines.push(s.clone()); self.bump(); } else { break; }
        }
        lines.join("\n")
    }

    pub(super) fn at_stmt_end(&self) -> bool { matches!(self.cur().kind, TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::RBrace | TokKind::Eof) }

    pub(super) fn after_brace(&mut self, open: usize) -> Option<usize> {
        let idx = self.pos.checked_add(open)?;
        if self.tokens.get(idx).is_none_or(|t| t.kind != TokKind::LBrace) { return None; }
        if self.bounded_annotation { return self.annotation_brace_end(idx); }
        if self.brace_close.is_empty() { self.build_brace_close(); }
        let end = *self.brace_close.get(idx)? as usize;
        (end > idx).then(|| end - self.pos)
    }

    fn remove_block_colon(&mut self) { self.report_block_colon(self.pos); self.bump(); }
    fn report_block_colon(&mut self, pos: usize) {
        let colon = &self.tokens[pos];
        let sep = if colon.ws_before || self.tokens[pos + 1].ws_before { "" } else { " " }; // Keep FLAG:{...} from becoming FLAG{...}
        self.diags.error_fix("E017", colon.span, "remove `:` before `{ ... }` for a statement block",
            Fix { line: 0, at: colon.span.start as usize, old: ":".into(), new: sep.into() });
    }

    // A statement if without else yields void. Keep record expressions with continuations.
    fn unpaired_block(&mut self) -> bool {
        if !self.at(&TokKind::Colon) { return false; }
        let Some(mut i) = self.after_brace(1) else { return false };
        if !matches!(self.peek(i).kind, TokKind::Newline | TokKind::Semi | TokKind::RBrace | TokKind::Dedent | TokKind::Eof) {
            return false;
        }
        while matches!(self.peek(i).kind, TokKind::Newline | TokKind::Semi) { i += 1; }
        !matches!(self.peek(i).kind, TokKind::Else | TokKind::Elif)
    }

    pub(super) fn trust_has_expr_cont(&mut self) -> bool {
        let arena = matches!(&self.peek(1).kind, TokKind::Ident(s) if s == "arena");
        let Some(i) = self.after_brace(if arena { 2 } else { 1 }) else { return false };
        if arena { return self.peek(i).kind == TokKind::Catch || self.at_inline_catch(i) && self.peek(i + 2).kind != TokKind::LBrace; }
        match self.peek(i).kind {
            TokKind::Else => self.peek(i + 1).kind != TokKind::Colon && !(self.in_inline_if() && self.peek(i + 1).kind == TokKind::LBrace),
            TokKind::AndAnd | TokKind::OrOr | TokKind::EqEq | TokKind::BangEq | TokKind::Lt | TokKind::LtEq | TokKind::Gt | TokKind::GtEq
            | TokKind::Plus | TokKind::Minus | TokKind::Star | TokKind::Slash | TokKind::Pct | TokKind::Amp | TokKind::Pipe | TokKind::Caret
            | TokKind::Shl | TokKind::Shr | TokKind::QDot | TokKind::QLBrack | TokKind::QQ | TokKind::Question | TokKind::As | TokKind::In | TokKind::Catch => true,
            TokKind::Dot | TokKind::LBrack | TokKind::LParen => !self.peek(i).ws_before,
            TokKind::Bang => self.at_inline_catch(i),
            _ => false,
        }
    }

    pub(super) fn try_parse_else_trap(&mut self) -> Option<StmtId> {
        if !matches!(&self.cur().kind, TokKind::Ident(s) if s == "trap")
            || self.peek(1).kind != TokKind::LParen || self.peek(1).ws_before || self.peek(2).kind != TokKind::RParen { return None; }
        let sp = self.bump().span;
        let callee = self.expr(Expr::Ident("trap".into()), sp);
        self.bump(); self.bump();
        let call = self.expr(Expr::Call { callee, type_args: Vec::new(), args: Vec::new() }, sp);
        Some(self.stmt(Stmt::Expr(call), sp))
    }

    pub(super) fn recover_line(&mut self) { self.skip_to_line_end(); self.skip_nl(); }

    fn skip_to_line_end(&mut self) {
        while !matches!(self.cur().kind, TokKind::Newline | TokKind::Dedent | TokKind::Eof) { self.bump(); }
    }

    pub(super) fn starts_explicit_type(&self) -> bool { self.type_tail.is_none() && self.starts_type_at(self.pos) }

    pub(super) fn starts_type_at(&self, i: usize) -> bool {
        let cur = self.tokens.get(i).unwrap_or(&EOF_TOKEN);
        match &cur.kind {
            TokKind::Star | TokKind::Const | TokKind::LBrack | TokKind::Question | TokKind::QLBrack | TokKind::Fn => true,
            TokKind::LParen => self.starts_type_at(i + 1),
            TokKind::Ident(s) => {
                let p1 = self.tokens.get(i + 1).unwrap_or(&EOF_TOKEN);
                let p2 = self.tokens.get(i + 2).unwrap_or(&EOF_TOKEN);
                is_scalar_type_name(s)
                    || is_upper_ident(s)
                    || p1.kind == TokKind::LBrack
                    || (p1.kind == TokKind::Dot && (p2.kind == TokKind::Type || matches!(&p2.kind, TokKind::Ident(t) if is_upper_ident(t))))
            }
            _ => false,
        }
    }

    pub(super) fn parse_type(&mut self) -> TypeExpr { self.parse_type_in(false, TypePosition::Ordinary) }
    fn parse_type_in(&mut self, named: bool, position: TypePosition) -> TypeExpr {
        if !self.enter_nest() { return TypeExpr::Void; }
        let r = self.parse_type_inner(named, position); self.depth -= 1; r
    }

    fn parse_type_inner(&mut self, named: bool, position: TypePosition) -> TypeExpr {
        if self.eat(&TokKind::Question) {
            return TypeExpr::Opt(Box::new(self.parse_type_in(named, position)));
        }
        if self.eat(&TokKind::QLBrack) {
            return TypeExpr::Opt(Box::new(self.parse_bracket_type(named, position)));
        }
        if self.eat(&TokKind::Const) {
            if self.eat(&TokKind::LBrack) {
                self.expect(&TokKind::RBrack, "`]` in `const []T`");
                return TypeExpr::Slice { is_const: true, inner: Box::new(self.parse_type_in(named, position)) };
            }
            self.expect(&TokKind::Star, "`*` or `[]` after `const`");
            return TypeExpr::Ptr { is_const: true, inner: Box::new(self.parse_type_in(named, position)) };
        }
        if self.eat(&TokKind::Star) {
            let is_const = self.eat(&TokKind::Const);
            return TypeExpr::Ptr { is_const, inner: Box::new(self.parse_type_in(named, position)) };
        }
        if self.eat(&TokKind::LBrack) { return self.parse_bracket_type(named, position); }
        let callable = self.at(&TokKind::Fn)
            || matches!(&self.cur().kind, TokKind::Ident(s) if s == "Fn" || s == "OwnedFn")
                && self.peek(1).kind == TokKind::LParen;
        if callable || self.at(&TokKind::LParen) {
            let token = self.bump();
            if callable { self.expect(&TokKind::LParen, "`(`"); }
            let types = self.parse_csv(&TokKind::RParen, |p| Some(p.parse_type()));
            self.expect(&TokKind::RParen, "`)`");
            if callable { return self.parse_callable_tail(token, types, named, position); }
            if types.len() == 1 { return types.into_iter().next().unwrap(); }
            return TypeExpr::Tuple(types);
        }
        let (first, _) = self.expect_ident("type name");
        let (module, name) = if (!self.cur().ws_before || !self.at_dot_record())
            && self.eat(&TokKind::Dot) {
            (Some(first), self.expect_member_ident("qualified type name").0)
        } else { (None, first) };
        if module.is_none() && name == "void" { return TypeExpr::Void; }
        let mut base = if !is_scalar_type_name(&name)
            && self.at(&TokKind::Lt) && !self.cur().ws_before
            && let Some(args) = self.try_parse_type_args()
        {
            TypeExpr::Generic { module, name, args }
        } else {
            match module { Some(m) => TypeExpr::Qual(m, name), None => TypeExpr::Named(name) }
        };
        let mut steps = 0;
        while self.at(&TokKind::LBrack) && !self.cur().ws_before {
            if !self.step_chain(&mut steps) { break; }
            self.bump();
            let len = self.parse_array_len();
            self.expect(&TokKind::RBrack, "`]`");
            base = TypeExpr::Array { inner: Box::new(base), len };
        }
        self.depth -= steps;
        base
    }

    fn parse_callable_tail(
        &mut self, token: Token, params: Vec<TypeExpr>, named: bool, position: TypePosition,
    ) -> TypeExpr {
        let declaration = position == TypePosition::DeclarationReturn;
        let inner = if declaration { position } else { TypePosition::CallableReturn };
        let ret = self.parse_opt_ret(named, inner).map(Box::new);
        // An ungrouped return type leaves the suffix for its enclosing callable.
        let fallible = position == TypePosition::Ordinary && self.eat(&TokKind::Bang);
        let err_set = if fallible {
            let set = self.parse_closure_err_set();
            // Share the parsed set with the site check, including nested generic payloads.
            self.arena.callable_sites.push((token.span, set.clone()));
            set
        } else { None };
        let TokKind::Ident(kind) = token.kind else { return TypeExpr::FnPtr { params, ret, fallible, err_set } };
        let owned = kind == "OwnedFn";
        let effects = if declaration && self.starts_forwarded_effect_list() {
            Vec::new()
        } else { self.parse_effects(true, named) };
        TypeExpr::Closure { owned, params, ret, effects, fallible, err_set }
    }

    fn parse_closure_err_set(&mut self) -> Option<Arc<ErrSetExpr>> {
        if self.at(&TokKind::LBrace) && self.peek(1).kind == TokKind::RBrace {
            self.bump();
            self.bump();
            return Some(Arc::default());
        }
        self.starts_err_set().then(|| Arc::new(self.parse_error_terms(true)))
    }

    fn parse_bracket_type(&mut self, named: bool, position: TypePosition) -> TypeExpr {
        if self.eat(&TokKind::RBrack) { return TypeExpr::Slice { is_const: false, inner: Box::new(self.parse_type_in(named, position)) }; }
        let len = self.parse_array_len();
        self.expect(&TokKind::RBrack, "`]`");
        TypeExpr::Array { inner: Box::new(self.parse_type_in(named, position)), len }
    }

    fn parse_array_len(&mut self) -> ArrayLen {
        if self.at(&TokKind::RBrack) || self.at_stmt_end() {
            self.diags.error("E015", self.cur().span, "expected array length integer or constant");
            return ArrayLen::Lit(0);
        }
        if let TokKind::Int(v) = self.cur().kind && self.peek(1).kind == TokKind::RBrack { self.bump(); return ArrayLen::Lit(v); }
        if matches!(self.cur().kind, TokKind::Ident(_)) {
            if self.peek(1).kind == TokKind::RBrack { return ArrayLen::Const(self.expect_ident("array length").0); }
            if self.peek(1).kind == TokKind::Dot && matches!(self.peek(2).kind, TokKind::Ident(_) | TokKind::Type) && self.peek(3).kind == TokKind::RBrack {
                let base = self.expect_ident("array length").0; self.bump();
                return ArrayLen::Prop(base, self.expect_member_ident("array length property").0);
            }
        }
        let eid = self.with_delim(false, false, Self::parse_expr);
        ArrayLen::Expr(eid)
    }

    pub(super) fn parse_csv<T>(&mut self, close: &TokKind, mut f: impl FnMut(&mut Self) -> Option<T>) -> Vec<T> {
        let mut out = Vec::new();
        while !self.at(close) && !self.at_stmt_end() {
            self.check_list_item();
            let before = self.pos;
            if let Some(v) = f(self) { out.push(v); }
            self.eat(&TokKind::Comma);
            if self.pos == before { self.bump(); }
        }
        out
    }

    fn eat_type_gt(&mut self) -> bool {
        if self.eat(&TokKind::Gt) { return true; }
        let mut kind = match self.cur().kind {
            TokKind::GtEq => TokKind::Eq,
            TokKind::Shr => TokKind::Gt,
            TokKind::ShrEq => TokKind::GtEq,
            _ => return false,
        };
        let span = self.cur().span;
        let split = span.start + 1;
        self.prev_span = Span { end: split, ..span };
        // After a closer, the operator can span two adjacent source tokens.
        let mut tail = Span { start: split, ..span };
        let next = self.peek(1);
        if next.span.start == span.end {
            let joined = match (&kind, &next.kind) {
                (TokKind::Eq, TokKind::Eq) => Some(TokKind::EqEq),
                (TokKind::Gt, TokKind::Gt) => Some(TokKind::Shr),
                (TokKind::Gt, TokKind::GtEq) => Some(TokKind::ShrEq),
                _ => None,
            };
            if let Some(op) = joined {
                kind = op;
                tail.end = next.span.end;
                self.pos += 1;
            }
        }
        self.type_tail = Some(Token { kind, span: tail, ..EOF_TOKEN });
        true
    }

    pub(super) fn try_parse_type_args(&mut self) -> Option<Vec<TypeExpr>> {
        if !self.at(&TokKind::Lt) { return None; }
        let mark = self.save();
        self.bump();
        let mut args = Vec::new();
        loop {
            if !self.starts_explicit_type() { self.restore(mark); return None; }
            args.push(self.parse_type());
            if self.diags.items.len() != mark.diags_len { self.restore(mark); return None; }
            if self.eat_type_gt() { return Some(args); }
            if !self.eat(&TokKind::Comma) { self.restore(mark); return None; }
            if self.eat_type_gt() { return Some(args); }
        }
    }
}
