use crate::ast::{Expr, Stmt, StmtId};
use crate::lexer::TokKind;
use crate::span::{Fix, Span};

use super::Parser;

impl Parser<'_> {
    fn starts_local_binding(&self, off: usize) -> bool {
        if !matches!(self.peek(off).kind, TokKind::Ident(_)) { return false; }
        matches!(self.peek(off + 1).kind, TokKind::Eq | TokKind::ColonEq | TokKind::Colon)
            || (self.peek(off + 1).ws_before && self.starts_type_at(self.pos + off + 1))
    }

    fn let_guard_eq(&self) -> bool {
        let mut off = 1;
        while matches!(self.peek(off).kind, TokKind::Ident(_)) && self.peek(off + 1).kind == TokKind::Comma {
            off += 2;
        }
        matches!(self.peek(off).kind, TokKind::Ident(_)) && self.peek(off + 1).kind == TokKind::Eq
            && !matches!(self.peek(off + 2).kind,
                TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::RBrace | TokKind::Eof)
    }

    /// Accept an optional binding or recover a misplaced local prefix.
    pub(super) fn strip_local_prefix(&mut self, start: &mut Span) -> Option<StmtId> {
        if self.at(&TokKind::Const)
            && !self.peek(1).nl_before
            && self.starts_local_binding(1)
            && !matches!(self.peek(2).kind, TokKind::Colon | TokKind::ColonEq)
        {
            let prefix = self.bump().span;
            self.diags.error("E010", prefix,
                "declare constants at module scope or write 'name Type = value' for a local binding");
            *start = self.cur().span;
            return None;
        }
        let guard = matches!(&self.cur().kind, TokKind::Ident(s) if s == "let") && self.let_guard_eq();
        let tuple_guard = guard && self.peek(2).kind == TokKind::Comma;
        let (is_let, has_mut, next_off) = match &self.cur().kind {
            TokKind::Mut if self.starts_local_binding(1) => (false, true, 1usize),
            TokKind::Ident(s) if s == "let" => {
                if self.peek(1).kind == TokKind::Mut && self.starts_local_binding(2) {
                    (true, true, 2)
                } else if guard || self.starts_local_binding(1) {
                    (true, false, 1)
                } else {
                    return None;
                }
            }
            _ => return None,
        };
        let sp = self.cur().span;
        let next = self.peek(next_off).span;
        let has_colon = self.peek(next_off + 1).kind == TokKind::Colon;
        let prev_end = self.peek(next_off - 1).span.end;
        let mut plain = None;
        if guard {
            match self.try_let_else(sp) { Ok(sid) => return Some(sid), Err(rhs) => plain = Some(rhs) }
        }
        let msg = if is_let {
            "ordinary locals do not use 'let' or 'mut'. Write 'x = ...'"
        } else {
            "locals in qq are mutable by default: write 'x = ...'"
        };
        let mut old = String::new();
        if is_let { old.push_str("let"); }
        if is_let && has_mut {
            let gap = self.peek(1).span.start.saturating_sub(sp.end) as usize;
            for _ in 0..gap { old.push(' '); }
            old.push_str("mut");
        } else if !is_let {
            old.push_str("mut");
        }
        let tail = next.start.saturating_sub(prev_end) as usize;
        for _ in 0..tail { old.push(' '); }
        // Only attach an automatic fix when tokens sit on one line with plain ASCII spaces.
        if next.start > sp.start && old.len() == (next.start - sp.start) as usize
            && !has_colon && !self.in_inline_if() && !tuple_guard
        {
            self.diags.error_fix("E010", sp, msg, Fix { line: 0, at: sp.start as usize, old, new: String::new() });
        } else {
            self.diags.error("E010", sp, msg);
        }
        if let Some((cond, init)) = plain {
            let value = self.finish_bound_else(cond, init, false);
            return Some(self.stmt(Stmt::Expr(value), sp));
        }
        self.bump();
        if is_let && has_mut { self.bump(); }
        if has_colon {
            self.recover_line();
            let z = self.expr(Expr::Int(0), *start);
            return Some(self.stmt(Stmt::Expr(z), *start));
        }
        *start = self.cur().span;
        None
    }
}
