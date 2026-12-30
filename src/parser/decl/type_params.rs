use super::{Parser, TokKind};
use std::collections::HashSet;

impl<'a> Parser<'a> {
    fn take_type_param_ident(&mut self) -> Option<&'a str> {
        if self.type_tail.is_some() {
            return None;
        }
        let token = self.tokens.get(self.pos)?;
        let TokKind::Ident(name) = &token.kind else {
            return None;
        };
        self.prev_span = token.span;
        self.pos += 1;
        Some(name)
    }

    pub(super) fn skip_type_param_list(&mut self) {
        let (pos, prev_span) = (self.pos, self.prev_span);
        if !self.eat(&TokKind::Lt) {
            return;
        }
        let mut any = false;
        while self.take_type_param_ident().is_some() {
            any = true;
            if !self.eat(&TokKind::Comma) {
                break;
            }
        }
        if !any || !self.eat(&TokKind::Gt) {
            self.pos = pos;
            self.prev_span = prev_span;
        }
    }

    pub(super) fn parse_type_params(&mut self) -> Vec<String> {
        self.parse_type_params_with_receiver(&[]).0
    }

    pub(super) fn parse_type_params_with_receiver(&mut self, receiver: &[String]) -> (Vec<String>, bool) {
        if !self.eat(&TokKind::Lt) {
            return (Vec::new(), true);
        }
        let first = self.pos;
        let mut malformed = false;
        let params = self.parse_csv(&TokKind::Gt, |p| {
            if let Some(name) = p.take_type_param_ident() {
                return Some(name.to_owned());
            }
            malformed = true;
            p.expected("E011", "type parameter");
            None
        });
        let last = self.pos;
        let complete = self.at(&TokKind::Gt) && !malformed;
        self.expect(&TokKind::Gt, "`>`");
        if complete {
            self.check_type_param_names(first, last, receiver, &params);
        }
        (params, complete)
    }

    fn check_type_param_names(&mut self, first: usize, last: usize, receiver: &[String], params: &[String]) {
        if params.is_empty() || (params.len() == 1 && receiver.is_empty()) {
            return;
        }
        // Revisit the identifier tokens only when a name needs a diagnostic.
        let mut spans = self.tokens[first..last]
            .iter()
            .filter_map(|tok| matches!(tok.kind, TokKind::Ident(_)).then_some(tok.span));
        let mut next = 0;
        let mut report = |i, name: &str| {
            let span = spans.nth(i - next).unwrap_or(self.prev_span);
            next = i + 1;
            self.diags
                .error("E118", span, format!("duplicate type parameter '{name}'"));
        };
        if receiver.len() + params.len() <= 16 {
            for (i, name) in params.iter().enumerate() {
                if receiver.contains(name) || params[..i].contains(name) {
                    report(i, name);
                }
            }
        } else {
            let mut seen = HashSet::with_capacity(receiver.len() + params.len());
            seen.extend(receiver);
            for (i, name) in params.iter().enumerate() {
                if !seen.insert(name) {
                    report(i, name);
                }
            }
        }
    }
}
