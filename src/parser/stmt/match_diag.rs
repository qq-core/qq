use crate::parser::{MAX_CHAIN, Parser};
use crate::lexer::TokKind;

impl Parser<'_> {
    pub(super) fn recover_qualified_match_variant(&mut self) {
        if self.peek(3).kind != TokKind::Dot || self.peek(1).kind != TokKind::Dot
            || !matches!(&self.cur().kind, TokKind::Ident(n) if n != "_")
            || !matches!(self.peek(2).kind, TokKind::Ident(_))
            || !(matches!(self.peek(5).kind, TokKind::Colon | TokKind::FatArrow | TokKind::LBrace | TokKind::LParen)
                || self.at_pattern_separator(5))
        { return; }
        let TokKind::Ident(variant) = &self.peek(4).kind else { return };
        let message = format!("write '.{variant}' in a match pattern. The matched value supplies the enum type");
        self.diags.error("E010", self.peek(3).span, message);
        self.bump(); self.bump(); self.bump();
    }

    fn nested_variant_head(&self, at: usize) -> Option<usize> {
        use TokKind::{Comma, Dot, Ident, LParen, RParen};
        let tok = self.peek(at);
        let next = self.peek(at + 1);
        let end = match &tok.kind {
            Dot if matches!(next.kind, Ident(_)) => at + 2,
            Ident(name) if name != "_" => match next.kind {
                Dot if !next.ws_before && matches!(self.peek(at + 2).kind, Ident(_))
                    && self.peek(at + 3).kind == LParen => at + 3,
                LParen => at + 1,
                _ => return None,
            },
            _ => return None,
        };
        let prev = &if at == 0 { self.previous_source_token()? } else { self.peek(at - 1) }.kind;
        if tok.kind != Dot { return (*prev != Dot).then_some(end); }
        // A unit after a name can be a spaced field access.
        let starts_item = matches!(prev, LParen | Comma)
            || tok.ws_before && (*prev == RParen || self.peek(end).kind == LParen);
        starts_item.then_some(end)
    }

    pub(super) fn recover_nested_variant_pattern(&mut self) -> bool {
        use TokKind::{Comma, Ident, LParen, RParen};
        let Some(mut end) = self.nested_variant_head(0) else { return false; };
        if self.peek(end).kind == LParen {
            let mut depth = 1;
            end += 1;
            while end < MAX_CHAIN as usize {
                if self.peek(end).kind == RParen {
                    depth -= 1;
                    end += 1;
                    if depth == 0 { break; }
                } else if let Some(head) = self.nested_variant_head(end) {
                    end = head;
                    if self.peek(end).kind == LParen {
                        end += 1;
                        depth += 1;
                        continue;
                    }
                } else if matches!(self.peek(end).kind, Ident(_)) { end += 1; }
                else { return false; }
                // Payload binding lists allow optional commas.
                if self.peek(end).kind == Comma { end += 1; }
            }
            if depth != 0 { return false; }
        }
        if !matches!(self.peek(end).kind, Comma | RParen | Ident(_)) && self.nested_variant_head(end).is_none() {
            return false;
        }
        let definite_variant = self.cur().kind == TokKind::Dot
            && self.previous_source_token().is_some_and(|t| matches!(t.kind, TokKind::LParen | TokKind::Comma));
        let msg = if definite_variant {
            "nested variant pattern. Bind the payload to a name, then match it inside this arm"
        } else {
            "expected a binding name. Bind the payload, then match a variant or compare a value inside this arm"
        };
        self.diags.error("E011", self.cur().span, msg);
        self.prev_span = self.peek(end - 1).span;
        self.pos += end;
        true
    }

    // Recover before parsing an expression so a following dot or minus starts the next pattern.
    pub(super) fn recover_indented_arm(&mut self, errors: usize) -> bool {
        if self.brace_depth != 0 || self.peek(1).kind != TokKind::Indent { return false; }
        let arrow = self.prev_span;
        self.bump();
        self.bump();
        self.skip_nl_and_docs();
        if self.diags.items.len() == errors {
            if self.at(&TokKind::LBrace) {
                self.diags.error("E010", arrow, "put '{' on the same line as '=>' for a braced arm, or use ':' for an indented body");
            } else if matches!(self.cur().kind, TokKind::Indent | TokKind::Dedent | TokKind::Eof) {
                self.diags.error("E010", arrow, "expected a match arm body after '=>'");
            } else {
                self.diags.error_fix("E010", arrow, "use ':' before an indented match arm body",
                    crate::span::Fix { line: 0, at: arrow.start as usize, old: "=>".into(), new: ":".into() });
            }
        }
        self.recover_indent();
        true
    }
}
