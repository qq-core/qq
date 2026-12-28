use crate::lexer::TokKind;
use crate::parser::Parser;
use crate::span::{Fix, Level, Span};

pub(super) struct ForSeparator {
    start: Span,
    at: usize,
    errors: usize,
    expected: &'static str,
}

impl Parser<'_> {
    pub(super) fn parse_for_separator(&mut self, start: Span, index: Option<&str>, value: &str) -> Option<ForSeparator> {
        if self.eat(&TokKind::In) { return None; }
        let expected = if index.is_some() { "`in`" } else { "`in`, `,`, or `..`" };
        let at = self.pos;
        // Only offer an edit for a physical separator token.
        if !value.is_empty() && index.is_none_or(|s| !s.is_empty())
            && self.tokens.get(at).is_some_and(|t| t.kind == TokKind::Eq)
            && self.eat(&TokKind::Eq) && self.pos > at
        {
            return Some(ForSeparator { start, at, errors: self.diags.items.len(), expected });
        }
        self.expect(&TokKind::In, expected);
        None
    }

    pub(super) fn report_for_separator(&mut self, sep: ForSeparator) {
        let eq = &self.tokens[sep.at];
        let body = self.cur();
        // The lexer reports before parsing, including errors in tokens it can recover.
        let clean = (self.at(&TokKind::LBrace) || self.at(&TokKind::Colon))
            && self.diags.items.len() == sep.errors
            && !self.diags.items.iter().any(|d| d.level == Level::Error && d.span.file == sep.start.file
                && d.span.start >= sep.start.start && d.span.start < body.span.start);
        if clean {
            let rhs = &self.tokens[sep.at + 1];
            let replacement = match (eq.ws_before, rhs.ws_before || rhs.nl_before) {
                (true, true) => "in", (true, false) => "in ", (false, true) => " in", (false, false) => " in ",
            };
            self.diags.error_fix("E010", eq.span, "write 'in' instead of '=' in a for loop",
                Fix { line: 0, at: eq.span.start as usize, old: "=".into(), new: replacement.into() });
        } else {
            self.diags.error("E010", eq.span, format!("expected {}, found '='", sep.expected));
        }
    }
}
