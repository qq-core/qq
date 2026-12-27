use super::Parser;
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
            return *k == Colon || !self.in_list_item && *k == LBrace;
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
                Pipe => return matches!(self.peek(i + 1).kind, LBrace | Colon) || (!errors && !self.in_list_item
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
