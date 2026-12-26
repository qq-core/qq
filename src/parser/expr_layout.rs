use crate::ast::ExprId;
use crate::lexer::TokKind;

use super::Parser;

impl Parser<'_> {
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
