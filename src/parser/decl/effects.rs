use super::Parser;
use crate::{lexer::TokKind, types::Effects};

enum EffectList {
    Function,
    Signature,
    Closure { named: bool },
}

impl Parser<'_> {
    pub(in crate::parser) fn parse_effects(&mut self, closure: bool, named: bool) -> Vec<String> {
        self.parse_effect_list(if closure { EffectList::Closure { named } } else { EffectList::Signature })
    }

    pub(super) fn parse_forwarded_effects(&mut self) -> Vec<String> {
        self.parse_effect_list(EffectList::Function)
    }

    fn effect_name_at(&self, offset: usize) -> bool {
        matches!(&self.peek(offset).kind, TokKind::Ident(name) if name != "req" && name != "ens")
            && self.peek(offset + 1).kind != TokKind::LParen
    }

    fn at_effect_name(&self) -> bool { !self.pending_eq() && self.effect_name_at(0) }

    // The forwarding marker belongs to the declaration, along with the preceding effects.
    pub(in crate::parser) fn starts_forwarded_effect_list(&self) -> bool {
        if !self.at(&TokKind::Uses) { return false; }
        let mut offset = 1;
        loop {
            if self.peek(offset).kind == TokKind::DotDot { return true; }
            if !self.effect_name_at(offset) { return false; }
            offset += 1;
            if matches!(self.peek(offset).kind, TokKind::Comma | TokKind::Pipe) { offset += 1; }
        }
    }

    fn at_parameter_after_effect(&self, has_entry: bool) -> bool {
        if self.at_use_param() { return true; }
        if !has_entry { return false; }
        // A typed or defaulted parameter may be named `mem`. Only the callback can default to none.
        let default = self.peek(1).kind == TokKind::Eq;
        let mut value = 2;
        while default && self.peek(value).kind == TokKind::LParen { value += 1; }
        (default && self.peek(value).kind != TokKind::None) || self.peek(1).kind == TokKind::Colon
            || self.starts_type_at(self.pos + 1)
    }

    fn spaced_forward_name(&self, closure: bool, named: bool) -> bool {
        let contextual = closure && matches!(&self.cur().kind, TokKind::Ident(name) if name == "req" || name == "ens")
            && (matches!(self.peek(1).kind, TokKind::Comma | TokKind::RParen | TokKind::RBrack
                | TokKind::RBrace | TokKind::Gt | TokKind::Shr | TokKind::GtEq | TokKind::ShrEq
                | TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::Eof)
                || (named && self.peek(1).kind == TokKind::Eq));
        (self.at_effect_name() || contextual) && !(named && self.at_parameter_after_effect(true))
    }

    fn recover_unsupported_forward(&mut self, closure: bool, named: bool) -> bool {
        let span = self.bump().span;
        self.diags.error("E010", span, "'uses ..name' needs a function or method definition. List the effects explicitly here");
        let same_line = !self.cur().nl_before;
        if self.at_ident() && same_line && (!self.cur().ws_before || self.spaced_forward_name(closure, named)) {
            self.bump();
        }
        same_line
    }

    fn at_contract_after_forwarding_marker(&self) -> bool {
        let TokKind::Ident(contract) = &self.cur().kind else { return false };
        if !self.cur().ws_before || !self.at_ident() || !matches!(contract.as_str(), "req" | "ens") { return false; }
        let TokKind::Ident(name) = &self.peek(1).kind else { return self.at_clause_kw(contract, true) };
        // The next word can still be an effect or the start of a contract.
        !matches!(name.as_str(), "req" | "ens")
            && !matches!(self.peek(2).kind, TokKind::Ident(_) | TokKind::DotDot | TokKind::Comma
                | TokKind::Pipe | TokKind::Colon | TokKind::LBrace | TokKind::Match
                | TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::RBrace | TokKind::Eof)
    }

    fn parse_effect_list(&mut self, kind: EffectList) -> Vec<String> {
        let mut effects = Vec::new();
        if !self.eat(&TokKind::Uses) { return effects; }
        let forward = matches!(kind, EffectList::Function);
        let closure = matches!(kind, EffectList::Closure { .. });
        let named = matches!(kind, EffectList::Closure { named: true });
        let mut has_entry = false;
        loop {
            if self.at(&TokKind::DotDot) {
                if forward {
                    self.bump();
                    if self.at_contract_after_forwarding_marker() {
                        self.expected("E011", "callback parameter name");
                        break;
                    }
                    let (name, _) = self.expect_ident("callback parameter name");
                    if !name.is_empty() { effects.push(format!("..{name}")); }
                } else if !self.recover_unsupported_forward(closure, named) && closure {
                    break;
                }
            } else {
                if !self.at_effect_name() || (named && self.at_parameter_after_effect(has_entry)) { break; }
                effects.push(self.expect_ident("effect name").0);
            }
            has_entry = true;
            if closure && self.at(&TokKind::Comma) && self.peek(1).kind != TokKind::DotDot {
                let TokKind::Ident(next) = &self.peek(1).kind else { break };
                if Effects::from_name(next).is_none() || self.starts_type_at(self.pos + 1) { break; }
            }
            if !self.eat(&TokKind::Comma) && !closure {
                let _ = self.eat_pipe_effect_sep(true);
            }
        }
        effects
    }
}
