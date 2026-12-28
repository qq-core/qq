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

    fn parse_effect_list(&mut self, kind: EffectList) -> Vec<String> {
        let mut effects = Vec::new();
        if !self.eat(&TokKind::Uses) { return effects; }
        let forward = matches!(kind, EffectList::Function);
        let closure = matches!(kind, EffectList::Closure { .. });
        loop {
            if !closure && self.at(&TokKind::DotDot) {
                let span = self.bump().span;
                if forward {
                    let (name, _) = self.expect_ident("callback parameter name");
                    if !name.is_empty() { effects.push(format!("..{name}")); }
                } else {
                    self.diags.error("E010", span, "'uses ..name' needs a function or method definition. List the effects explicitly here");
                    if self.at_ident() && !self.cur().nl_before
                        && (!self.cur().ws_before || self.at_effect_name()) { self.bump(); }
                }
            } else {
                if !self.at_effect_name() { break; }
                if matches!(kind, EffectList::Closure { named: true }) {
                    if self.at_use_param() { break; }
                    // A typed or defaulted parameter may be named `mem`. Only the callback can default to none.
                    if !effects.is_empty() {
                        let default = self.peek(1).kind == TokKind::Eq;
                        let mut value = 2;
                        while default && self.peek(value).kind == TokKind::LParen { value += 1; }
                        if (default && self.peek(value).kind != TokKind::None) || self.peek(1).kind == TokKind::Colon
                            || self.starts_type_at(self.pos + 1) { break; }
                    }
                }
                effects.push(self.expect_ident("effect name").0);
            }
            if closure && self.at(&TokKind::Comma) {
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
