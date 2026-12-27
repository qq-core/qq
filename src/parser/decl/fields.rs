use super::{FieldDecl, Parser, TokKind, default_uint, drain_typed, mk_field};

impl Parser<'_> {
    // A modifier followed by an explicit type is still an ordinary field name.
    fn field_modifier(&self, word: &str) -> bool {
        self.at_clause_kw(word, false) && matches!(self.peek(1).kind, TokKind::Ident(_))
            && (self.peek(2).kind == TokKind::Colon || !self.starts_group_type(1))
    }

    /// Parses `a b c` (default uint), `a b c u16`, `a: u16`, `ident byte[16]`, or `p *Task`.
    pub(super) fn parse_field_group(&mut self, out: &mut Vec<FieldDecl>, stop_at_rparen: bool) {
        let mut pending = Vec::new();
        let (mut is_pkg, mut readonly) = (false, false);
        while !self.at_stmt_end() && !self.at(&TokKind::RBrace) && !(stop_at_rparen && self.at(&TokKind::RParen)) {
            if !pending.is_empty() && (self.eat(&TokKind::Colon) || self.starts_group_type(0)) {
                let ty = self.parse_type_in(true, false);
                drain_typed(&mut pending, ty, out, mk_field);
                self.eat(&TokKind::Comma);
                return;
            }
            if !self.at_ident() {
                if pending.is_empty() { self.expected("E011", "field name"); }
                break;
            }
            if !stop_at_rparen {
                if self.field_modifier("pkg") { self.bump(); is_pkg = true; }
                if self.field_modifier("readonly") { self.bump(); readonly = true; }
            }
            let (n, sp) = self.expect_ident("field name");
            pending.push((n, (is_pkg, readonly), sp));
            self.eat(&TokKind::Comma);
        }
        drain_typed(&mut pending, default_uint(), out, mk_field);
    }
}
