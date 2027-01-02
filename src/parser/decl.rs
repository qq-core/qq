use crate::ast::{
    Decl, EnumVariant, ErrSetExpr, ExprId, FieldDecl, FnDecl, IfaceMethod, Param,
    StmtId, TypeExpr,
};
use crate::lexer::TokKind;
use crate::span::Span;

use super::{BLOCK_OPTS, FrameOpts, ITEMS_OPTS, Parser, VAL_BLOCK_OPTS};

mod effects;
mod type_params;

fn default_uint() -> TypeExpr {
    TypeExpr::Named("uint".into())
}

mod fields;

fn drain_typed<T, F>(
    pending: &mut Vec<(String, F, Span)>,
    ty: TypeExpr,
    out: &mut Vec<T>,
    mut mk: impl FnMut(String, TypeExpr, F, Span) -> T,
) {
    for (name, flag, span) in pending.drain(..) {
        out.push(mk(name, ty.clone(), flag, span));
    }
}

fn mk_field(name: String, ty: TypeExpr, (is_pkg, readonly): (bool, bool), span: Span) -> FieldDecl {
    FieldDecl { name, ty, is_pkg, readonly, span }
}

fn mk_param(name: String, ty: TypeExpr, use_fields: bool, span: Span) -> Param {
    Param { name, ty, use_fields, default: None, span }
}

impl Parser<'_> {
    pub(super) fn parse_decl(&mut self, doc: String) -> Option<Decl> {
        let start = self.cur().span;
        self.eat(&TokKind::Pub);
        match &self.cur().kind {
            TokKind::Test => Some(self.parse_test(start, doc)),
            TokKind::Enum => Some(self.parse_enum(start, doc)),
            TokKind::Iface => Some(self.parse_iface(start, doc)),
            TokKind::Type => Some(self.parse_err_alias(start, doc)),
            TokKind::Packed => {
                self.bump();
                self.eat(&TokKind::Struct);
                Some(self.parse_struct(start, true, doc))
            }
            TokKind::Struct => {
                self.bump();
                Some(self.parse_struct(start, false, doc))
            }
            TokKind::Const => {
                self.bump();
                Some(self.parse_const(start, doc))
            }
            TokKind::Mut => {
                self.bump();
                Some(self.parse_global(start, doc))
            }
            TokKind::Extern => {
                self.bump();
                Some(self.parse_extern(start, doc))
            }
            TokKind::Fn => {
                self.bump();
                let fallible = self.eat(&TokKind::Bang);
                Some(Decl::Fn(self.parse_fn(start, fallible, doc)))
            }
            TokKind::Bang => {
                self.bump();
                Some(Decl::Fn(self.parse_fn(start, true, doc)))
            }
            TokKind::Ident(_) => {
                if self.is_fn_decl() {
                    Some(Decl::Fn(self.parse_fn(start, false, doc)))
                } else {
                    match self.check_top_transfer_habit() {
                        1 => None,
                        2 => Some(Decl::Fn(self.parse_fn(start, false, doc))),
                        _ => Some(self.parse_const(start, doc)),
                    }
                }
            }
            _ => {
                self.unexpected_token("E012", "at top level");
                self.recover_decl();
                None
            }
        }
    }

    pub(super) fn is_fn_decl(&mut self) -> bool {
        let mark = self.save();
        self.bump();
        self.skip_type_param_list();
        let ok = if self.at(&TokKind::LParen) {
            true
        } else if self.eat(&TokKind::Dot) && self.at_member_ident() {
            self.bump();
            self.skip_type_param_list();
            self.at(&TokKind::LParen)
        } else {
            false
        };
        self.restore(mark);
        ok
    }

    fn test_fn_head(&mut self) -> bool {
        use TokKind::*;
        if self.peek(1).kind != LParen { return false; }
        if self.peek(2).kind == RParen { return true; }
        let mark = self.save(); self.pos += 2;
        let ok = loop {
            if !self.at_ident() { break false; }
            self.bump();
            if self.eat(&Comma) { continue; }
            if self.at(&LParen) || !self.starts_explicit_type() { break false; }
            self.parse_type_in(true, super::TypePosition::Ordinary);
            if self.diags.items.len() != mark.diags_len || self.type_tail.is_some() { break false; }
            if !self.eat(&Comma) { break self.at(&RParen); }
        };
        self.restore(mark);
        ok
    }

    fn parse_test(&mut self, start: Span, doc: String) -> Decl {
        if self.test_fn_head() { return Decl::Fn(self.parse_fn(start, false, doc)); }
        self.bump();
        let name = if let TokKind::Str(b) = &self.cur().kind {
            let s = String::from_utf8_lossy(b).into_owned();
            self.bump();
            s
        } else {
            self.diags.error("E013", self.cur().span, "expected test name string");
            "unnamed".into()
        };
        let body = self.parse_block();
        Decl::Test { name, body, span: self.span_from(start) }
    }

    fn parse_enum(&mut self, start: Span, doc: String) -> Decl {
        self.bump();
        let (name, _) = self.expect_ident("enum name");
        let type_params = self.parse_type_params();
        let variants = self.parse_framed(ITEMS_OPTS, Self::parse_enum_variant);
        Decl::Enum { is_pkg: false, non_exhaustive: false, zero_valid: None, name, type_params, variants, doc, span: self.span_from(start) }
    }

    fn parse_enum_variant(&mut self) -> Option<EnumVariant> {
        if !self.at_ident() {
            self.expect_ident("enum variant");
            return None;
        }
        let (name, vsp) = self.expect_ident("enum variant");
        let mut fields = Vec::new();
        if self.eat(&TokKind::LParen) {
            while !self.at(&TokKind::RParen) && !self.at_stmt_end() {
                let before = self.pos;
                if self.starts_explicit_type()
                    && !(self.at_ident() && self.peek(1).kind == TokKind::Colon)
                {
                    let fsp = self.cur().span;
                    let ty = self.parse_type();
                    fields.push(mk_field(format!("_{}", fields.len()), ty, (false, false), self.span_from(fsp)));
                    self.eat(&TokKind::Comma);
                } else {
                    self.parse_field_group(&mut fields, true);
                }
                if self.pos == before {
                    self.bump();
                }
            }
            self.expect(&TokKind::RParen, "`)`");
        }
        if self.at(&TokKind::Eq) {
            use TokKind::*;
            let off = 1 + usize::from(matches!(self.peek(1).kind, Minus | Plus));
            if matches!(self.peek(off).kind, Int(_))
                && matches!(self.peek(off + 1).kind, Comma | Newline | Semi | Dedent | RBrace | Eof)
            {
                let eq = self.bump();
                self.diags.error("E011", eq.span, "enum values are implicit. Use 'match' to map variants to integers.");
                for _ in 0..off { self.bump(); }
            }
        }
        Some(EnumVariant { name, fields, span: self.span_from(vsp) })
    }

    fn parse_iface(&mut self, start: Span, doc: String) -> Decl {
        self.bump();
        let (name, _) = self.expect_ident("interface name");
        let methods = self.parse_framed(ITEMS_OPTS, Self::parse_iface_method);
        Decl::Iface { name, methods, doc, span: self.span_from(start) }
    }

    fn parse_iface_method(&mut self) -> Option<IfaceMethod> {
        let msp = self.cur().span;
        self.eat(&TokKind::Fn);
        let prefix_bang = self.eat(&TokKind::Bang);
        if !self.at_member_ident() {
            self.expected("E019", "interface method name");
            self.recover_method();
            return None;
        }
        let (name, _) = self.expect_member_ident("interface method name");
        let params = self.parse_paren_params(false);
        let ret = self.parse_opt_ret(false, super::TypePosition::DeclarationReturn);
        let suffix_bang = self.eat(&TokKind::Bang);
        if suffix_bang && self.at_ident() {
            let _ = self.parse_err_set();
        }
        let effects = self.parse_effects(false, false);
        if prefix_bang || suffix_bang {
            self.diags.error("E019", msp, "fallible methods are not allowed in `iface` declarations");
        }
        Some(IfaceMethod { name, params, ret, effects, span: self.span_from(msp) })
    }

    fn parse_err_alias(&mut self, start: Span, doc: String) -> Decl {
        self.bump();
        let (name, _) = self.expect_ident("error alias name");
        let has_eq = self.at(&TokKind::Eq);
        self.expect(&TokKind::Eq, "`=`");
        let expr = if has_eq && !self.at_ident() && (self.at(&TokKind::LParen) || self.starts_explicit_type()) {
            self.diags.error("E011", self.cur().span, "'type' only names error sets. Write the type inline or define a struct");
            self.parse_type();
            ErrSetExpr::default()
        } else {
            self.parse_err_set()
        };
        Decl::ErrAlias { name, expr, doc, span: self.span_from(start) }
    }

    pub(super) fn starts_err_set(&self) -> bool {
        self.at_ident() && !(self.cur().ws_before && (self.at_clause_kw("req", true) || self.at_clause_kw("ens", true)))
    }

    fn parse_err_set(&mut self) -> ErrSetExpr { self.parse_error_terms(false) }

    pub(super) fn parse_error_terms(&mut self, stop_before_closure_block: bool) -> ErrSetExpr {
        let mut set = ErrSetExpr::default();
        let mut remove = false;
        loop {
            let (mut tag, start) = self.expect_ident("error tag");
            if tag.is_empty() { break; }
            if self.at(&TokKind::Dot) && matches!(self.peek(1).kind, TokKind::Ident(_)) {
                self.bump();
                let (member, _) = self.expect_ident("error alias name");
                tag.push('.');
                tag.push_str(&member);
            }
            if self.at(&TokKind::LParen) {
                let paren = self.bump().span;
                let qualified = tag.contains('.');
                if qualified {
                    self.diags.error("E010", paren, "qualified error aliases do not take a payload type");
                } else if remove {
                    self.diags.error("E010", paren, "subtract the bare error tag without its payload type");
                }
                let ty = self.parse_err_payload_type(!qualified && !remove);
                self.end_payload();
                self.arena.has_payload_type = true;
                if !remove { set.payloads.push((set.add.len(), ty, self.span_from(start))); }
            }
            if remove { set.sub.push(tag); } else { set.add.push(tag); }
            remove = self.eat(&TokKind::Minus);
            if !remove {
                // Leave the delimiter for the closure body or result diagnostic.
                if stop_before_closure_block && self.at(&TokKind::Pipe)
                    && matches!(self.peek(1).kind, TokKind::LBrace | TokKind::Colon | TokKind::Arrow) { break; }
                if !self.eat(&TokKind::Pipe) { break; }
            }
        }
        set
    }

    fn parse_err_payload_type(&mut self, allowed: bool) -> TypeExpr {
        if self.at_ident() {
            let next = self.peek(1);
            let colon = next.kind == TokKind::Colon;
            let ty = self.peek(1 + usize::from(colon));
            // Preserve parenthesized callable heads and tight array suffixes.
            let starts = matches!(ty.kind, TokKind::Ident(_) | TokKind::Const | TokKind::Star
                | TokKind::Question | TokKind::LBrack | TokKind::QLBrack | TokKind::Fn)
                || (ty.kind == TokKind::LParen && (colon || !matches!(&self.cur().kind,
                    TokKind::Ident(name) if matches!(name.as_str(), "Fn" | "OwnedFn"))));
            if !next.nl_before && !ty.nl_before && (colon || ty.ws_before) && starts {
                let name = self.bump().span;
                if colon { self.bump(); }
                if allowed {
                    self.diags.error("E010", name, "write only the payload type here. Bind the name in the catch arm");
                }
            }
        }
        self.parse_type()
    }

    fn parse_opt_decl_type(&mut self) -> Option<TypeExpr> {
        if self.eat(&TokKind::Colon) || (!self.at(&TokKind::Eq) && !self.at_stmt_end()) {
            Some(self.parse_type())
        } else {
            None
        }
    }

    fn parse_const(&mut self, start: Span, doc: String) -> Decl {
        let (name, _) = self.expect_ident("constant name");
        let ty = self.parse_opt_decl_type();
        self.expect(&TokKind::Eq, "`=`");
        let value = self.parse_expr();
        Decl::Const { is_pkg: false, name, ty, value, doc, span: self.span_from(start) }
    }

    fn parse_global(&mut self, start: Span, doc: String) -> Decl {
        let (name, _) = self.expect_ident("global name");
        let ty = self.parse_opt_decl_type();
        let value = self.eat(&TokKind::Eq).then(|| self.parse_expr());
        Decl::Global { name, ty, value, doc, span: self.span_from(start) }
    }

    fn parse_extern(&mut self, start: Span, doc: String) -> Decl {
        if self.eat(&TokKind::Struct) { return self.parse_opaque_struct(start, doc); }
        self.eat(&TokKind::Fn);
        let link_name = if let TokKind::Str(b) = &self.cur().kind {
            let s = String::from_utf8_lossy(b).into_owned();
            self.bump();
            Some(s)
        } else {
            None
        };
        let (name, _) = self.expect_ident("extern function name");
        let params = self.parse_paren_params(false);
        let ret = self.parse_opt_ret(false, super::TypePosition::DeclarationReturn);
        let effects = self.parse_effects(false, false);
        let (reqs, ens) = self.parse_contracts(false);
        Decl::ExternFn { name, link_name, params, ret, effects, reqs, ens, doc, span: self.span_from(start) }
    }

    fn parse_struct(&mut self, start: Span, packed: bool, doc: String) -> Decl {
        let (name, _) = self.expect_ident("struct name");
        let type_params = self.parse_type_params();
        let mut fields = Vec::new();
        self.parse_framed(ITEMS_OPTS, |p| {
            p.parse_field_group(&mut fields, false);
            None::<()>
        });
        Decl::Struct { is_pkg: false, name, type_params, packed, opaque: false, zero_valid: None, fields, doc, span: self.span_from(start) }
    }

    pub(super) fn parse_opt_ret(&mut self, named: bool, position: super::TypePosition) -> Option<TypeExpr> {
        let arrow = self.eat(&TokKind::Arrow);
        (arrow || self.starts_explicit_type()).then(|| self.parse_type_in(named, position))
    }

    fn parse_contracts(&mut self, skip_nl: bool) -> (Vec<ExprId>, Vec<ExprId>) {
        let (mut reqs, mut ens) = (Vec::new(), Vec::new());
        while self.at_clause_kw("req", false) || self.at_clause_kw("ens", false) {
            let is_req = self.at_clause_kw("req", false);
            self.bump();
            let e = self.parse_contract_expr();
            (if is_req { &mut reqs } else { &mut ens }).push(e);
            if skip_nl {
                self.skip_nl();
            }
        }
        (reqs, ens)
    }

    fn parse_contract_expr(&mut self) -> ExprId {
        let start = self.cur().span;
        let (id, full) = (self.parse_expr(), self.span_from(start));
        self.arena.record_contract_span(id, full);
        id
    }

    fn parse_fn(&mut self, start: Span, mut fallible: bool, doc: String) -> FnDecl {
        let (first, _) = if self.at(&TokKind::Fail) {
            self.recover_fail_name()
        } else if self.at(&TokKind::Test) && self.peek(1).kind == TokKind::LParen {
            let token = self.bump();
            self.diags.error("E011", token.span, "'test' is reserved. Rename the function or quote the test name.");
            ("test".into(), token.span)
        } else {
            self.expect_ident("function name")
        };
        let (first_tp, complete) = self.parse_type_params_with_receiver(&[]);
        let (recv, recv_type_params, name, type_params) = if self.eat(&TokKind::Dot) {
            let (m, _) = self.expect_member_ident("method name");
            let receiver_aliases = if complete { first_tp.as_slice() } else { &[] };
            let (method_tp, _) = self.parse_type_params_with_receiver(receiver_aliases);
            (Some(first), first_tp, m, method_tp)
        } else {
            (None, Vec::new(), first, first_tp)
        };
        let params = self.parse_paren_params(true);
        let ret = self.parse_opt_ret(false, super::TypePosition::DeclarationReturn);
        let mut err_set = None;
        if self.eat(&TokKind::Bang) {
            fallible = true;
            if self.starts_err_set() {
                err_set = Some(self.parse_err_set());
            }
        }
        let err_at = self.prev_span.end;
        let effects = self.parse_forwarded_effects();
        let header_ends = (err_at, self.prev_span.end);
        let (mut reqs, mut ens) = self.parse_contracts(true);
        let has_ret = ret.as_ref().is_some_and(|t| !matches!(t, TypeExpr::Void));
        let first = if type_params.is_empty() && recv_type_params.is_empty() {
            self.typed_body_start(ret.as_ref(), recv.as_deref())
        } else { None };
        if first.is_some_and(|i| self.starts_local(i)) { self.remove_block_colon(); }
        let body = if self.at(&TokKind::Match) {
            let msp = self.cur().span; vec![self.parse_match_in(msp, has_ret)]
        } else {
            self.parse_fn_body(&mut reqs, &mut ens, has_ret, first.is_some() && self.at(&TokKind::Colon))
        };
        FnDecl {
            is_pkg: false, intrinsic: None,
            recv, recv_type_params, name, type_params, fallible, params, ret,
            err_set, header_ends, effects, reqs, ens, body, doc, span: self.span_from(start),
        }
    }

    fn parse_fn_body(&mut self, reqs: &mut Vec<ExprId>, ens: &mut Vec<ExprId>, has_ret: bool, typed: bool) -> Vec<StmtId> {
        let (pos, errors) = (self.pos, self.diags.items.len());
        let (mut started, opts) = (false, if has_ret { VAL_BLOCK_OPTS } else { BLOCK_OPTS });
        self.parse_body(FrameOpts { fn_body: true, ..opts }, |p| {
            if !started && p.at_clause_kw("req", true) { p.bump(); reqs.push(p.parse_contract_expr()); return None; }
            if !started && p.at_clause_kw("ens", true) { p.bump(); ens.push(p.parse_contract_expr()); return None; }
            started = true;
            let stmt = p.parse_stmt();
            if typed && has_ret && p.diags.items.len() == errors && p.single_result(pos, stmt) {
                p.report_block_colon(pos);
                while p.eat(&TokKind::Semi) {}
            }
            Some(stmt)
        })
    }

    fn maybe_parse_default(&mut self, allow: bool, out: &mut [Param]) {
        if !self.at(&TokKind::Eq) { return; }
        let eq = self.bump().span;
        // Consume even a forbidden default as one expression before the next parameter.
        let start = self.cur().span;
        let def = self.with_flags(true, false, Self::parse_expr);
        if !allow {
            self.diags.error("E014", eq, "default parameter values are not allowed here");
        } else if let Some(p) = out.last_mut() {
            self.arena.exprs[def.0 as usize].1 = self.span_from(start);
            p.default = Some(def);
        }
    }

    fn at_use_param(&self) -> bool {
        self.at_clause_kw("use", false) && matches!(self.peek(1).kind, TokKind::Ident(_))
    }

    // A spaced bracket starts the type of the preceding names. A suffix array
    // attaches to its element type without a space.
    fn starts_group_type(&self, off: usize) -> bool {
        self.type_tail.is_none() && self.starts_type_at(self.pos + off)
            && !(matches!(self.peek(off).kind, TokKind::Ident(_)) && self.peek(off + 1).kind == TokKind::LBrack
                && (self.peek(off + 1).ws_before || self.peek(off + 2).kind == TokKind::RBrack))
    }

    fn parse_paren_params(&mut self, allow_defaults: bool) -> Vec<Param> {
        self.expect(&TokKind::LParen, "`(`");
        let mut out = Vec::new();
        let mut pending = Vec::new();
        while !self.at(&TokKind::RParen) && !self.at_stmt_end() {
            // Preserve even untyped `use NAME`. Write `use: T` to name the parameter itself.
            let use_fields = self.at_use_param();
            if use_fields { self.bump(); }
            if use_fields && !pending.is_empty() {
                drain_typed(&mut pending, default_uint(), &mut out, mk_param);
            }
            if !pending.is_empty() && !use_fields && (self.eat(&TokKind::Colon) || self.starts_group_type(0)) {
                let ty = self.parse_type_in(true, super::TypePosition::Ordinary);
                drain_typed(&mut pending, ty, &mut out, mk_param);
                self.maybe_parse_default(allow_defaults, &mut out);
                self.eat(&TokKind::Comma);
                continue;
            }
            if self.at_ident() {
                let (n, sp) = self.expect_ident("parameter name");
                pending.push((n, use_fields, sp));
                if self.eat(&TokKind::Colon) || self.starts_group_type(0) {
                    let ty = self.parse_type_in(true, super::TypePosition::Ordinary);
                    drain_typed(&mut pending, ty, &mut out, mk_param);
                    self.maybe_parse_default(allow_defaults, &mut out);
                } else if self.at(&TokKind::Eq) {
                    drain_typed(&mut pending, default_uint(), &mut out, mk_param);
                    self.maybe_parse_default(allow_defaults, &mut out);
                }
                self.eat(&TokKind::Comma);
            } else {
                self.unexpected_token("E014", "in parameter list");
                self.bump();
            }
        }
        drain_typed(&mut pending, default_uint(), &mut out, mk_param);
        self.expect(&TokKind::RParen, "`)`");
        out
    }
}
