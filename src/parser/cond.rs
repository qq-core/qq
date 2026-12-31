use crate::ast::{Expr, ExprId, Stmt, StmtId};
use crate::lexer::TokKind;
use crate::types::is_scalar_type_name;

use super::{Parser, is_upper_ident};

impl Parser<'_> {
    pub(super) fn at_cond_as_bind(&self) -> bool {
        self.at(&TokKind::As)
            && matches!(
                &self.peek(1).kind,
                TokKind::Ident(s) if !is_scalar_type_name(s) && !is_upper_ident(s)
            )
            && (matches!(self.peek(2).kind, TokKind::Colon | TokKind::LBrace)
                || matches!(&self.peek(2).kind, TokKind::Ident(s) if s == "inv"))
    }

    pub(super) fn parse_cond_maybe_bind(&mut self) -> (Option<String>, ExprId) {
        // Check the whole left side first. 'let' can itself be the binding or a function.
        let prefix = match &self.cur().kind {
            TokKind::Ident(s) if s == "let" && self.peek(1).kind != TokKind::Comma =>
                1 + usize::from(self.peek(1).kind == TokKind::Mut),
            TokKind::Mut => 1,
            _ => 0,
        };
        let parens = usize::from(self.peek(prefix).kind == TokKind::LParen);
        let first = prefix + parens;
        let tuple = self.peek(first + 1).kind == TokKind::Comma;
        if (tuple || prefix != 0) && matches!(self.peek(first).kind, TokKind::Ident(_)) {
            let mut i = first + 1;
            while self.peek(i).kind == TokKind::Comma {
                i += 1;
                if !matches!(self.peek(i).kind, TokKind::Ident(_)) { break; }
                i += 1;
            }
            if (parens == 0 || self.peek(i).kind == TokKind::RParen)
                && matches!(self.peek(i + parens).kind, TokKind::Eq | TokKind::ColonEq)
            {
                let keyword = match self.previous_source_token().map(|t| &t.kind) {
                    Some(TokKind::While) => "while",
                    Some(TokKind::Elif) => "elif",
                    _ => "if",
                };
                let span = self.peek(if tuple { first + 1 } else { 0 }).span;
                let msg = if tuple {
                    format!("condition bindings accept one name. Use `{keyword} pair = value: a, b = pair` for an optional pair \
                             or `a, b = value` for a plain pair")
                } else {
                    format!("write `{keyword} name = value: ...` to bind an optional")
                };
                self.diags.error("E010", span, msg);
                for _ in 0..=i + parens { self.bump(); }
                let _ = self.parse_expr();
                return (None, self.expr(Expr::Bool(true), span));
            }
        }
        if let TokKind::Ident(n) = &self.cur().kind
            && matches!(self.peek(1).kind, TokKind::Eq | TokKind::ColonEq)
        {
            let name = n.clone();
            self.bump();
            self.bump();
            return (Some(name), self.parse_expr());
        }
        let in_call = self.in_call_arg;
        let e = self.with_flags(in_call, true, Self::parse_expr);
        if self.at_cond_as_bind() {
            self.bump();
            return (Some(self.expect_ident("binding name").0), e);
        }
        (None, e)
    }

    // A bare number cannot be the source of an optional guard.
    pub(super) fn recover_inline_else(&mut self, val_block: bool) -> Option<(Vec<StmtId>, Vec<StmtId>)> {
        if !self.at(&TokKind::Colon) { return None; }
        let n = 1 + usize::from(self.peek(1).kind == TokKind::Minus);
        if !matches!(self.peek(n).kind, TokKind::Int(_) | TokKind::Float(_))
            || self.peek(n + 1).kind != TokKind::Else || (1..=n + 2).any(|i| self.peek(i).nl_before)
            || !matches!(self.peek(n + 2).kind, TokKind::Ident(_) | TokKind::Int(_) | TokKind::Float(_)
                | TokKind::LParen | TokKind::Minus)
        { return None; }
        self.bump();
        let start = self.cur().span;
        let e = self.with_flags(false, false, Self::parse_expr);
        let then_body = vec![self.stmt(Stmt::Expr(e), start)];
        if !self.at(&TokKind::Else) { return Some((then_body, Vec::new())); }
        let at = self.bump().span;
        self.diags.error("E010", at, "write 'else: ...' or 'else { ... }' for the other branch");
        let ve = self.val_end();
        self.set_val_end(if val_block { 3 } else { 0 });
        let s = self.with_flags(false, false, Self::parse_stmt);
        self.set_val_end(ve);
        Some((then_body, vec![s]))
    }
}
