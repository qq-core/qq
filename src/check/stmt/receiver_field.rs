//! Explain implicit field resolution in assignment diagnostics.
use super::*;
use std::fmt::Write as _;

impl Checker<'_> {
    pub(super) fn hint_receiver_field(
        &mut self,
        arena: &Arena,
        target: ExprId,
        span: Span,
        first: usize,
    ) {
        if first >= self.diags.items.len() {
            return;
        }
        let Expr::Ident(name) = arena.get_expr(target).0 else {
            return;
        };
        let (sid, index, self_field) = match self.expr_res.get(&target) {
            Some(ExprRes::SelfField(sid, index)) => (*sid, *index, true),
            Some(ExprRes::WithField(_, sid, index)) => (*sid, *index, false),
            _ => return,
        };
        let field = &self.types.structs[sid.0 as usize].fields[index].name;
        if name != field {
            return;
        }
        for diag in &mut self.diags.items[first..] {
            if diag.code == "E116" && diag.span == span {
                let _ = write!(diag.msg, " (name '{name}' resolves to ");
                if self_field {
                    let _ = write!(diag.msg, "receiver field 'self.{field}'");
                } else {
                    diag.msg.push_str("a field introduced by 'with'");
                }
                diag.msg.push_str(". Declare a local with an explicit type or use a different name)");
            }
        }
    }
}
