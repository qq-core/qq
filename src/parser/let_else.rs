use crate::ast::{Expr, ExprId, Stmt, StmtId};
use crate::lexer::TokKind;
use crate::span::{Fix, Span};

use super::Parser;

impl Parser<'_> {
    fn starts_local_binding(&self, off: usize) -> bool {
        if !matches!(self.peek(off).kind, TokKind::Ident(_)) { return false; }
        matches!(self.peek(off + 1).kind, TokKind::Eq | TokKind::ColonEq | TokKind::Colon)
            || (self.peek(off + 1).ws_before && self.starts_type_at(self.pos + off + 1))
    }

    // A prefix can be wrong even when the following binding is well formed.
    fn binding_op(&self, mut off: usize) -> Option<usize> {
        while matches!(self.peek(off).kind, TokKind::Ident(_)) {
            match self.peek(off + 1).kind {
                TokKind::Comma => off += 2,
                TokKind::Eq | TokKind::ColonEq => return Some(off + 1),
                _ => break,
            }
        }
        None
    }

    pub(super) fn local_const_error(&mut self, prefix: Span) {
        self.diags.error("E010", prefix,
            "declare constants at module scope or write 'name Type = value' for a local binding");
    }

    /// Accept an optional binding or recover a misplaced local prefix.
    pub(super) fn strip_local_prefix(&mut self, start: &mut Span) -> Option<StmtId> {
        if self.at(&TokKind::Const)
            && !self.peek(1).nl_before
            && self.starts_local_binding(1)
            && self.peek(2).kind != TokKind::ColonEq
        {
            if self.peek(2).kind == TokKind::Colon {
                let mark = self.save();
                let prefix = self.bump().span;
                let stmt = self.try_parse_typed_decl(self.cur().span, false, Some(prefix));
                if stmt.is_none() { self.restore(mark); }
                return stmt;
            }
            let prefix = self.bump().span;
            self.local_const_error(prefix);
            *start = self.cur().span;
            return None;
        }
        let (is_let, has_mut) = match &self.cur().kind {
            TokKind::Mut => (false, true),
            TokKind::Ident(s) if s == "let" => (true, self.peek(1).kind == TokKind::Mut),
            _ => return None,
        };
        if is_let && self.word_assignment(1).is_some() { return None; }
        let off = if is_let && has_mut { 2 } else { 1 };
        let op = self.binding_op(off);
        if op.is_none() && !self.starts_local_binding(off) { return None; }
        let sp = self.cur().span;
        let prev = self.peek(off - 1).span;
        let next = self.peek(off).span;
        let has_colon = self.peek(off + 1).kind == TokKind::Colon;
        let tuple = self.peek(off + 1).kind == TokKind::Comma;
        let first = self.arena.exprs.len();
        let errors = self.diags.items.len();
        let plain = if let Some(op) = op
            && !matches!(self.peek(op + 1).kind, TokKind::Semi | TokKind::Dedent | TokKind::RBrace | TokKind::Eof)
        {
            let canonical = is_let && !has_mut && self.peek(op).kind == TokKind::Eq;
            match self.try_let_else(sp, off, canonical) {
                Ok(id) => return Some(id),
                Err(value) if self.recover_split_else() => return Some(self.stmt(Stmt::Expr(value), sp)),
                Err(value) => Some(value),
            }
        } else { None };
        // A final inline arm can consume a guard that looks like the binding's fallback.
        let guarded = self.arena.exprs[first..].iter().any(|(e, _)|
            matches!(e, Expr::IfExpr { cond_bind: Some(name), .. } if name == "$v"));
        let msg = if guarded {
            "write 'x = ...' for a local or 'let x = (value) else: ...' for an optional binding"
        } else if is_let {
            "ordinary locals do not use 'let' or 'mut'. Write 'x = ...'"
        } else {
            "locals in qq are mutable by default: write 'x = ...'"
        };
        // Only replace the actual prefix and plain spaces, never an intervening comment.
        let old = self.source.and_then(|src| {
            let spaces = |a: u32, b: u32| src.src.get(a as usize..b as usize)
                .is_some_and(|gap| gap.bytes().all(|c| c == b' '));
            if !spaces(prev.end, next.start) || off == 2 && !spaces(sp.end, prev.start) { return None; }
            src.src.get(sp.start as usize..next.start as usize)
        });
        let complete = (op.is_none() || plain.is_some()) && errors == self.diags.items.len();
        if complete && !guarded && !has_colon && !self.in_inline_if() && !tuple && let Some(old) = old {
            self.diags.error_fix("E010", sp, msg, Fix { line: 0, at: sp.start as usize, old: old.into(), new: String::new() });
        } else {
            self.diags.error("E010", sp, msg);
        }
        if let Some(value) = plain { return Some(self.stmt(Stmt::Expr(value), sp)); }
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

    // Err carries the already parsed ordinary initializer for the prefix diagnostic.
    fn try_let_else(&mut self, start: Span, off: usize, canonical: bool) -> Result<StmtId, ExprId> {
        for _ in 0..off { self.bump(); }
        let mut names = Vec::new();
        while self.peek(1).kind == TokKind::Comma {
            names.push(self.expect_ident("variable name").0);
            self.bump();
        }
        let name = self.expect_ident("variable name").0;
        self.bump();
        let inline = self.in_inline_if() && (!self.at(&TokKind::Newline) || self.brace_depth > 0);
        self.assigned_value(|p| {
            // Nested if expressions consume their own else first.
            let cond = p.parse_expr();
            p.set_in_inline_if(inline);
            let next = p.peek(1);
            let block = matches!(next.kind, TokKind::Colon | TokKind::LBrace);
            let outer_else = inline && (next.kind == TokKind::If && !next.nl_before || !canonical && block);
            if !p.at(&TokKind::Else) || outer_else {
                p.check_stmt_trailing_habit();
                return Err(cond);
            }
            if !canonical || !block {
                if canonical {
                    p.diags.error("E010", p.cur().span, "optional 'let' bindings require 'else:' or 'else { ... }'");
                } else {
                    p.diags.error("E010", start, "write 'let name = value else: ...' or 'let name = value else { ... }' for an optional binding");
                }
                p.recover_let_else(block);
                return Ok(p.stmt(Stmt::Expr(cond), start));
            }
            let value = p.finish_bound_else(cond, p.arena.get_expr(cond).1, true);
            if !names.is_empty() {
                names.push(name);
                return Ok(p.stmt(Stmt::Unpack { names, value, shadow: true }, start));
            }
            // Keep an owning wildcard live for cleanup without introducing a readable name.
            let name = if name == "_" { "$discard".into() } else { name };
            Ok(p.stmt(Stmt::DeclVar { name, ty: None, value: Some(value) }, start))
        }).unwrap_or_else(|| {
            let bad = self.expr(Expr::Int(0), self.prev_span);
            Ok(self.stmt(Stmt::Expr(bad), start))
        })
    }

    // A wrapped initializer can already have consumed its final newline and dedent.
    // Never remove the prefix when the fallback starts on the next line.
    fn recover_split_else(&mut self) -> bool {
        if self.in_inline_if() { return false; }
        let nl = usize::from(self.at(&TokKind::Newline));
        let indented = self.peek(nl).kind == TokKind::Indent;
        let offset = nl + usize::from(indented);
        if self.peek(offset).kind != TokKind::Else { return false; }
        for _ in 0..offset { self.bump(); }
        self.diags.error("E010", self.cur().span, "put 'else' on the same line as the value, as in 'let x = value else: return'");
        self.recover_let_else(matches!(self.peek(1).kind, TokKind::Colon | TokKind::LBrace));
        if indented { self.recover_indent(); }
        true
    }

    fn recover_let_else(&mut self, block: bool) {
        self.bump();
        if self.at(&TokKind::Newline) && self.peek(1).kind == TokKind::Indent {
            self.bump();
            self.bump();
            self.recover_indent();
        } else if !self.at_stmt_end() {
            // Ignore fixes inside this fallback and keep depth errors and the next statement.
            let errors = self.diags.items.len();
            if block { self.parse_block(); } else { self.parse_stmt(); }
            let limit = self.diags.items.drain(errors..).find(|d| d.code == "E020");
            self.diags.items.extend(limit);
        }
    }
}
