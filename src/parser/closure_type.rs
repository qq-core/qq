use crate::ast::{ErrSetExpr, TypeExpr};

use super::{Parser, TokKind};

impl Parser<'_> {
    pub(super) fn parse_fn_ptr_type(&mut self, named: bool, return_position: bool) -> TypeExpr {
        let token = self.bump();
        self.expect(&TokKind::LParen, "`(`");
        let saved_td = self.tdepth();
        self.set_tdepth(0);
        let params = self.parse_csv(&TokKind::RParen, |p| Some(p.parse_type()));
        self.set_tdepth(saved_td);
        self.expect(&TokKind::RParen, "`)`");
        let ret = self.parse_opt_ret(named).map(Box::new);
        // An ungrouped return type leaves the suffix for its enclosing callable.
        let fallible = !return_position && !self.pending_gt && self.eat(&TokKind::Bang);
        let err_set = if fallible {
            let set = self.parse_closure_err_set();
            // Keep bare aliases for uninstantiated declarations. Payloads have their own gate.
            self.arena.callable_sites.push((token.span, set.as_ref().filter(|s| s.payloads.is_empty()).cloned()));
            set
        } else { None };
        let TokKind::Ident(kind) = token.kind else { return TypeExpr::FnPtr { params, ret, fallible, err_set } };
        let owned = kind == "OwnedFn";
        let effects = if self.pending_gt || self.pending_eq() { Vec::new() } else { self.parse_effects(true, named) };
        TypeExpr::Closure { owned, params, ret, effects, fallible, err_set }
    }

    fn parse_closure_err_set(&mut self) -> Option<Box<ErrSetExpr>> {
        if self.at(&TokKind::LBrace) && self.peek(1).kind == TokKind::RBrace {
            self.bump();
            self.bump();
            return Some(Box::default());
        }
        self.starts_err_set().then(|| Box::new(self.parse_error_terms(true)))
    }
}
