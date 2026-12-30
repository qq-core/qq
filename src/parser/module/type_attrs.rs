use super::Parser;
use crate::ast::Decl;
use crate::lexer::TokKind;
use crate::span::Span;

#[derive(Default)]
pub(super) struct TypeAttrs {
    non_exhaustive: Option<Span>,
    zero_valid: Option<Span>,
}

impl TypeAttrs {
    pub(super) fn is_empty(&self) -> bool { self.non_exhaustive.is_none() && self.zero_valid.is_none() }

    pub(super) fn accepts(&self, p: &mut Parser<'_>) -> bool {
        if self.is_empty() { return true; }
        let kind = if p.at(&TokKind::Pub) { &p.peek(1).kind } else { &p.cur().kind };
        let (at, message) = if !matches!(kind, TokKind::Enum) && let Some(at) = self.non_exhaustive {
            (at, "'@non_exhaustive' must precede an enum declaration")
        } else if !matches!(kind, TokKind::Struct | TokKind::Packed | TokKind::Enum) && let Some(at) = self.zero_valid {
            (at, "'@zero_valid' requires a record or enum declaration")
        } else {
            return true;
        };
        p.diags.error("E012", at, message);
        false
    }

    pub(super) fn bind(self, decl: &mut Decl) {
        if self.is_empty() { return; }
        let span = match decl {
            Decl::Struct { zero_valid, span, .. } => {
                *zero_valid = self.zero_valid;
                span
            }
            Decl::Enum { non_exhaustive, zero_valid, span, .. } => {
                *non_exhaustive = self.non_exhaustive.is_some();
                *zero_valid = self.zero_valid;
                span
            }
            _ => return,
        };
        for at in [self.non_exhaustive, self.zero_valid].into_iter().flatten() {
            span.start = span.start.min(at.start);
        }
    }

    pub(super) fn parse(p: &mut Parser<'_>) -> Self {
        let mut attrs = TypeAttrs::default();
        while p.at(&TokKind::At) {
            let TokKind::Ident(name) = &p.peek(1).kind else { break };
            let (slot, duplicate) = match name.as_str() {
                "non_exhaustive" => (&mut attrs.non_exhaustive, "duplicate '@non_exhaustive' attribute"),
                "zero_valid" => (&mut attrs.zero_valid, "duplicate '@zero_valid' attribute"),
                _ => break,
            };
            let at = p.bump().span;
            p.bump();
            if slot.is_some() { p.diags.error("E012", at, duplicate); }
            else { *slot = Some(at); }
            while p.eat(&TokKind::Newline) {}
        }
        attrs
    }
}
