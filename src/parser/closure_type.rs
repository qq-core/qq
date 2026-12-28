use std::sync::Arc;
use crate::ast::{ErrSetExpr, TypeExpr};

use super::{Parser, TokKind, TypePosition};

impl Parser<'_> {
    pub(super) fn parse_fn_ptr_type(&mut self, named: bool, position: TypePosition) -> TypeExpr {
        let token = self.bump();
        self.expect(&TokKind::LParen, "`(`");
        let saved_td = self.tdepth();
        self.set_tdepth(0);
        let params = self.parse_csv(&TokKind::RParen, |p| Some(p.parse_type()));
        self.set_tdepth(saved_td);
        self.expect(&TokKind::RParen, "`)`");
        let declaration = position == TypePosition::DeclarationReturn;
        let inner = if declaration { position } else { TypePosition::CallableReturn };
        let ret = self.parse_opt_ret(named, inner).map(Box::new);
        // An ungrouped return type leaves the suffix for its enclosing callable.
        let fallible = position == TypePosition::Ordinary && !self.pending_gt && self.eat(&TokKind::Bang);
        let err_set = if fallible {
            let set = self.parse_closure_err_set();
            // Share the parsed set with the site check, including nested generic payloads.
            self.arena.callable_sites.push((token.span, set.clone()));
            set
        } else { None };
        let TokKind::Ident(kind) = token.kind else { return TypeExpr::FnPtr { params, ret, fallible, err_set } };
        let owned = kind == "OwnedFn";
        let effects = if self.pending_gt || self.pending_eq() || declaration && self.starts_forwarded_effect_list() {
            Vec::new()
        } else { self.parse_effects(true, named) };
        TypeExpr::Closure { owned, params, ret, effects, fallible, err_set }
    }

    fn parse_closure_err_set(&mut self) -> Option<Arc<ErrSetExpr>> {
        if self.at(&TokKind::LBrace) && self.peek(1).kind == TokKind::RBrace {
            self.bump();
            self.bump();
            return Some(Arc::default());
        }
        self.starts_err_set().then(|| Arc::new(self.parse_error_terms(true)))
    }
}
