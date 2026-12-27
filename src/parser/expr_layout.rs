use crate::ast::ExprId;
use crate::lexer::{TokKind, Token};

use super::Parser;

pub(super) fn coalesce_exit_kind(kind: &TokKind) -> bool {
    matches!(kind, TokKind::Return | TokKind::Fail | TokKind::Break | TokKind::Continue)
}

#[derive(Clone, Copy, Default)]
pub(super) struct StatementLine {
    start: usize,
    scanned_end: usize,
    depth: usize,
}

impl StatementLine {
    pub(super) fn new(start: usize) -> Self { Self { start, scanned_end: start, depth: 0 } }

    fn at_base(&mut self, tokens: &[Token], pos: usize) -> bool {
        if self.scanned_end > pos { *self = Self::new(self.start); }
        for token in &tokens[self.scanned_end..pos] {
            match token.kind {
                TokKind::LParen | TokKind::LBrack | TokKind::QLBrack | TokKind::LBrace => self.depth += 1,
                TokKind::RParen | TokKind::RBrack | TokKind::RBrace => self.depth = self.depth.saturating_sub(1),
                _ => {}
            }
        }
        self.scanned_end = pos;
        self.depth == 0
    }
}

impl Parser<'_> {
    // A call can suppress the newline inside a braced body even though its
    // next statement starts there. Nested expressions keep their layout.
    pub(super) fn leading_deref_statement(&mut self) -> bool {
        self.statement_line.start != 0 && self.pos > self.statement_line.start && self.cur().nl_before
            && self.statement_line.at_base(self.tokens, self.pos)
    }

    // A reserved exit at brace level selects a block. An inline arm can
    // already use the same exit inside an anonymous record field.
    pub(super) fn at_coalesce_exit_block(&mut self) -> bool {
        let (mut i, mut group, mut inline) = (1, 0usize, false);
        loop {
            match &self.peek(i).kind {
                TokKind::Eof | TokKind::RBrace => return false,
                TokKind::LBrace => {
                    let Some(end) = self.after_brace(i) else { return false };
                    i = end;
                    inline = false;
                    continue;
                }
                TokKind::LParen | TokKind::LBrack | TokKind::QLBrack => { group += 1; inline = false; }
                TokKind::RParen | TokKind::RBrack => {
                    let Some(depth) = group.checked_sub(1) else { return false };
                    group = depth;
                    inline = false;
                }
                kind if group == 0 && !inline && coalesce_exit_kind(kind) => return true,
                TokKind::Newline | TokKind::Doc(_) => {}
                kind => inline = matches!(kind, TokKind::QQ | TokKind::Else | TokKind::Colon | TokKind::Catch | TokKind::FatArrow),
            }
            i += 1;
        }
    }

    pub(super) fn with_brace<T>(&mut self, f: impl FnOnce(&mut Self) -> T) -> T {
        let prev = std::mem::replace(&mut self.in_brace, true);
        let result = f(self);
        self.in_brace = prev;
        result
    }

    pub(super) fn with_flags<T>(&mut self, in_call_arg: bool, stop_at_as: bool, f: impl FnOnce(&mut Self) -> T) -> T {
        let (prev_arg, prev_as) = (self.in_call_arg, self.stop_at_as);
        (self.in_call_arg, self.stop_at_as) = (in_call_arg, stop_at_as);
        let result = f(self);
        (self.in_call_arg, self.stop_at_as) = (prev_arg, prev_as);
        result
    }

    pub(super) fn with_delim<T>(&mut self, in_call_arg: bool, stop_at_as: bool, f: impl FnOnce(&mut Self) -> T) -> T {
        let (prev_if, prev_end) = (self.in_inline_if(), self.val_end());
        // The next !tag belongs to the enclosing arm only outside this delimiter.
        let outer = std::mem::take(&mut self.no_inline_catch);
        self.set_in_inline_if(false);
        self.set_val_end(0);
        let result = self.with_spaced_record(false, |p| p.with_flags(in_call_arg, stop_at_as, f));
        self.set_in_inline_if(prev_if);
        self.set_val_end(prev_end);
        self.no_inline_catch = outer;
        result
    }

    pub(super) fn with_spaced_record<T>(&mut self, allow: bool, f: impl FnOnce(&mut Self) -> T) -> T {
        let prev = std::mem::replace(&mut self.spaced_record, allow);
        let result = f(self);
        self.spaced_record = prev;
        result
    }

    pub(super) fn parse_before_block(&mut self) -> ExprId {
        self.with_spaced_record(false, Self::parse_expr)
    }

    // Some expression positions allow a brace to start another statement or list item.
    pub(super) fn at_record_suffix(&self) -> bool {
        self.at(&TokKind::LBrace) && (!self.cur().ws_before || self.spaced_record && !self.cur().nl_before)
    }
}
