use crate::ast::{Alternatives, Pattern};
use crate::lexer::TokKind;
use crate::parser::Parser;

impl Parser<'_> {
    pub(super) fn parse_pattern(&mut self, indents: &mut usize) -> Pattern {
        let start = self.cur().span;
        let first = self.parse_single_pattern();
        if !self.eat_pattern_separator(indents) { return first; }
        let mut items = Alternatives::default();
        items.push(first, start);
        loop {
            let start = self.cur().span;
            items.push(self.parse_single_pattern(), start);
            if !self.eat_pattern_separator(indents) { break; }
        }
        Pattern::Or(items)
    }

    pub(super) fn at_pattern_separator(&self, off: usize) -> bool {
        match self.peek(off).kind {
            TokKind::Pipe | TokKind::Comma => true,
            TokKind::Newline => match self.peek(off + 1).kind {
                TokKind::Pipe => true,
                TokKind::Indent => self.peek(off + 2).kind == TokKind::Pipe,
                _ => false,
            },
            _ => false,
        }
    }

    fn eat_pattern_separator(&mut self, indents: &mut usize) -> bool {
        if !self.at_pattern_separator(0) { return false; }
        if self.eat(&TokKind::Newline) && self.eat(&TokKind::Indent) { *indents += 1; }
        self.bump();
        true
    }

    // The body consumes its own dedent. Close only the levels opened by leading pipes.
    pub(super) fn close_pattern_indents(&mut self, indents: usize, errors: usize) {
        self.eat(&TokKind::Comma);
        self.skip_nl();
        for _ in 0..indents {
            if self.eat(&TokKind::Dedent) || self.at(&TokKind::Eof) { continue; }
            if self.diags.items.len() == errors {
                self.diags.error("E016", self.cur().span, "align the next match arm with the first pattern");
            }
            self.recover_indent();
        }
    }

    fn parse_range_bound(&mut self) -> Option<i128> {
        match &self.cur().kind {
            TokKind::Int(v) => { let v = i128::from(*v); self.bump(); Some(v) }
            TokKind::Minus => {
                self.bump();
                if let TokKind::Int(v) = self.cur().kind { self.bump(); Some(-i128::from(v)) } else {
                    self.diags.error("E011", self.cur().span, "expected integer after `-` in range pattern");
                    None
                }
            }
            TokKind::Char(c) => { let c = i128::from(*c); self.bump(); Some(c) }
            _ => {
                self.diags.error("E011", self.cur().span, "expected integer or char upper bound in range pattern");
                None
            }
        }
    }

    fn parse_single_pattern(&mut self) -> Pattern {
        self.recover_qualified_match_variant();
        let pat = match &self.cur().kind {
            TokKind::Ident(s) if s == "_" => { self.bump(); Pattern::Wild }
            TokKind::True => { self.bump(); Pattern::Bool(true) }
            TokKind::False => { self.bump(); Pattern::Bool(false) }
            TokKind::Int(v) => { let v = i128::from(*v); self.bump(); Pattern::Int(v) }
            TokKind::Minus => {
                self.bump();
                if let TokKind::Int(v) = self.cur().kind { self.bump(); Pattern::Int(-i128::from(v)) } else {
                    self.diags.error("E011", self.cur().span, "expected integer after `-` in pattern");
                    Pattern::Wild
                }
            }
            TokKind::Char(c) => { let c = *c; self.bump(); Pattern::Char(c) }
            TokKind::Str(b) => { let b = b.clone(); self.bump(); Pattern::Str(b) }
            TokKind::Dot => {
                self.bump();
                let (name, _) = self.expect_ident("variant");
                Pattern::Variant { name, dot: true, binds: self.parse_pat_binds() }
            }
            TokKind::Ident(s) => {
                let mut name = s.clone();
                self.bump();
                if self.eat(&TokKind::Dot) {
                    name.push('.');
                    name.push_str(&self.expect_ident("variant").0);
                }
                Pattern::Variant { name, dot: false, binds: self.parse_pat_binds() }
            }
            _ => {
                let message = if self.at(&TokKind::None) {
                    "bind the optional with 'if value = optional:' and handle 'none' with 'else:'"
                } else { "expected match pattern" };
                self.diags.error("E011", self.cur().span, message);
                self.bump();
                Pattern::Wild
            }
        };
        if let Some(lo) = match pat { Pattern::Int(v) => Some(v), Pattern::Char(c) => Some(i128::from(c)), _ => None } {
            let inc = self.eat(&TokKind::DotDotEq);
            if inc || self.eat(&TokKind::DotDot) {
                return self.parse_range_bound().map_or(Pattern::Wild, |hi| Pattern::Range { lo, hi, inclusive: inc });
            }
        }
        pat
    }

    fn parse_pat_binds(&mut self) -> Vec<String> {
        if !self.eat(&TokKind::LParen) { return Vec::new(); }
        let binds = self.parse_csv(&TokKind::RParen, |p| {
            if p.recover_nested_variant_pattern() { return None; }
            let (b, _) = p.expect_ident("binding name");
            (!b.is_empty()).then_some(b)
        });
        self.expect(&TokKind::RParen, "`)`");
        binds
    }
}
