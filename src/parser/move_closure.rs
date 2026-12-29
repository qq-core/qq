use super::{MAX_NEST, Parser};
use crate::lexer::TokKind;

impl Parser<'_> {
    // Scan delimiters without parsing types. An array index can contain another move | a[i].
    pub(super) fn move_header(&self) -> bool {
        use TokKind::*;
        let empty_end = match self.peek(1).kind {
            OrOr => 2,
            Pipe => match self.peek(2).kind {
                Pipe => 3,
                Ident(_) => 0,
                _ => return false,
            },
            _ => return false,
        };
        if empty_end != 0 {
            let k = &self.peek(empty_end).kind;
            return matches!(k, Colon | Arrow) || !self.in_list_item && *k == LBrace;
        }
        let (mut i, mut type_args) = (3, 0usize);
        let (mut callable, mut errors) = (false, false);
        loop {
            match self.peek(i).kind {
                Eof | Semi | Newline | Dedent | RBrace | LBrace => return false,
                LParen | LBrack | QLBrack => {
                    if self.peek(i).kind == LParen {
                        callable |= match &self.peek(i - 1).kind {
                            Fn => true,
                            Ident(name) => name == "Fn" || name == "OwnedFn",
                            _ => false,
                        };
                    }
                    let Some(end) = self.after_move_type_group(i) else { return false };
                    i = end;
                    continue;
                }
                Bang if callable => {
                    let Some(end) = self.after_callback_errors(i + 1) else { return false };
                    errors = true;
                    i = end;
                    continue;
                }
                // In a call, move | x y | z can be two arguments. A colon after x rules that out.
                Pipe => return matches!(self.peek(i + 1).kind, LBrace | Colon | Arrow) || (!errors && !self.in_list_item
                    && (self.peek(3).kind == Colon || !self.in_call_arg && matches!(self.peek(3).kind, Ident(_)))),
                Lt if !self.peek(i).ws_before => type_args += 1,
                Gt => type_args = type_args.saturating_sub(1),
                Shr => type_args = type_args.saturating_sub(2),
                Comma if type_args == 0 => callable = false,
                Ident(_) | Star | Colon | Comma | Dot | Lt | Fn | Arrow | Uses | Const | Question | Type => {}
                _ => return false,
            }
            i += 1;
        }
    }

    // Keep union and subtraction tokens within one callable error set.
    fn after_callback_errors(&self, mut i: usize) -> Option<usize> {
        use TokKind::*;
        if self.peek(i).kind == LBrace && self.peek(i + 1).kind == RBrace { return Some(i + 2); }
        while matches!(self.peek(i).kind, Ident(_)) {
            i += 1;
            if self.peek(i).kind == Dot && matches!(self.peek(i + 1).kind, Ident(_)) { i += 2; }
            if self.peek(i).kind == LParen { i = self.after_move_type_group(i)?; }
            if !matches!(self.peek(i).kind, Pipe | Minus) || !matches!(self.peek(i + 1).kind, Ident(_)) { break; }
            i += 1;
        }
        Some(i)
    }

    fn after_move_type_group(&self, open: usize) -> Option<usize> {
        use TokKind::*;
        let (mut i, mut depth) = (open + 1, 1usize);
        while depth != 0 {
            match self.peek(i).kind {
                LParen | LBrack | QLBrack => depth += 1,
                RParen | RBrack => depth -= 1,
                LBrace if self.peek(i - 1).kind == Bang && self.peek(i + 1).kind == RBrace => i += 1,
                Eof | Semi | Newline | Dedent | RBrace | LBrace => return Option::None,
                _ => {}
            }
            i += 1;
        }
        Some(i)
    }

    pub(super) fn reject_lambda_result(&mut self, moved: bool) -> bool {
        use TokKind::*;
        if !self.at(&Arrow) { return false; }
        let span = self.cur().span;
        let callable = if moved { "OwnedFn" } else { "Fn" };
        self.diags.error("E010", span, format!(
            "Remove '->' and its type. To specify the result type, use a binding of type '{callable}(...) T'"
        ));
        self.bump();
        if matches!(self.cur().kind, Ident(_) | Star | Const | LBrack | Question | QLBrack | Fn | LParen) {
            // Skip a well-formed type without keeping its annotations.
            let mark = self.save();
            self.parse_type();
            let parsed = self.diags.items.len() == mark.diags_len
                && self.type_tail.is_none() && self.pos > mark.pos;
            let (mut end, mut prev) = (self.pos, self.prev_span);
            self.restore(mark);
            if parsed {
                // A lone closer at the end of a list item may belong to the list.
                if (self.in_call_arg || self.in_list_item)
                    && matches!(self.tokens[end - 1].kind, RParen | RBrack)
                    && Self::result_statement_end(&self.peek(end - self.pos).kind)
                {
                    end -= 1;
                    prev = self.tokens[end - 1].span;
                }
                (self.pos, self.prev_span) = (end, prev);
            } else {
                self.skip_bad_result_type();
            }
        }
        true
    }

    fn skip_bad_result_type(&mut self) {
        use TokKind::*;
        while !self.closure_result_boundary() {
            if matches!(self.cur().kind, LParen | LBrack | QLBrack) {
                // Keep inner separators only when the group closes before an outer boundary.
                if let Some(end) = self.after_bad_result_group() {
                    let next = &self.peek(end).kind;
                    if Self::result_delimiter(next) ||
                        !self.in_call_arg && !self.in_list_item && Self::result_statement_end(next)
                    {
                        for _ in 0..end { self.bump(); }
                        return;
                    }
                }
                break;
            }
            self.bump();
        }
        while !self.closure_result_boundary() { self.bump(); }
    }

    fn after_bad_result_group(&self) -> Option<usize> {
        use TokKind::*;
        let mut parens = [false; MAX_NEST as usize];
        let mut depth = 0;
        for i in 0.. {
            let t = self.peek(i);
            if i > 0 && t.nl_before || Self::result_statement_end(&t.kind) { return Option::None; }
            match t.kind {
                LParen | LBrack | QLBrack => {
                    *parens.get_mut(depth)? = t.kind == LParen;
                    depth += 1;
                }
                RParen | RBrack => {
                    depth -= 1;
                    if parens[depth] != (t.kind == RParen) { return Option::None; }
                    if depth == 0 { return Some(i + 1); }
                }
                LBrace => return Option::None,
                _ => {}
            }
        }
        Option::None
    }

    fn result_delimiter(kind: &TokKind) -> bool {
        use TokKind::*;
        matches!(kind, Colon | LBrace | Comma | RParen | RBrack)
    }

    fn result_statement_end(kind: &TokKind) -> bool {
        use TokKind::*;
        matches!(kind, Newline | Semi | Dedent | RBrace | Eof)
    }

    pub(super) fn closure_result_boundary(&self) -> bool {
        self.at_stmt_end() || Self::result_delimiter(&self.cur().kind)
    }

    // A bare prefix cannot supply a parameter type at the closing pipe or a separator.
    pub(super) fn missing_move_type(&mut self) -> bool {
        use TokKind::*;
        let mut i = 0;
        loop {
            match self.peek(i).kind {
                Star | Const | Question => i += 1,
                LBrack | QLBrack if self.peek(i + 1).kind == RBrack => i += 2,
                Pipe | Comma => {
                    for _ in 0..i { self.bump(); }
                    self.diags.error("E010", self.cur().span, "expected a type for the closure parameter");
                    return true;
                }
                _ => return false,
            }
        }
    }
}
