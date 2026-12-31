use super::{Arena, CallArg, Expr, ExprId, Span};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum AssignOp {
    Set,
    Add,
    Sub,
    Mul,
    Div,
    Rem,
    And,
    Or,
    Xor,
    Shl,
    Shr,
    QQ,
    Max,
    Min,
}

impl AssignOp {
    pub fn to_bin(self) -> Option<BinOp> {
        Some(match self {
            Self::Add => BinOp::Add,
            Self::Sub => BinOp::Sub,
            Self::Mul => BinOp::Mul,
            Self::Div => BinOp::Div,
            Self::Rem => BinOp::Rem,
            Self::And => BinOp::And,
            Self::Or => BinOp::Or,
            Self::Xor => BinOp::Xor,
            Self::Shl => BinOp::Shl,
            Self::Shr => BinOp::Shr,
            Self::Set | Self::QQ | Self::Max | Self::Min => return None,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum UnOp {
    Neg,
    BitNot,
    Not,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum BinOp {
    Add,
    Sub,
    Mul,
    Div,
    Rem,
    And,
    Or,
    Xor,
    Shl,
    Shr,
    LogAnd,
    LogOr,
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

impl BinOp {
    pub fn prec(self) -> u8 {
        match self {
            Self::LogOr => 1,
            Self::LogAnd => 2,
            Self::Eq | Self::Ne | Self::Lt | Self::Le | Self::Gt | Self::Ge => 3,
            // The parser handles ?? at precedence 4 between comparisons and bitwise OR.
            Self::Or => 5,
            Self::Xor => 6,
            Self::And => 7,
            Self::Shl | Self::Shr => 8,
            Self::Add | Self::Sub => 9,
            Self::Mul | Self::Div | Self::Rem => 10,
        }
    }

    pub fn is_cmp(self) -> bool {
        matches!(self, Self::Eq | Self::Ne | Self::Lt | Self::Le | Self::Gt | Self::Ge)
    }
}

impl Arena {
    pub(crate) fn binary(&mut self, op: BinOp, lhs: ExprId, rhs: ExprId, span: Span) -> ExprId {
        if !matches!(op, BinOp::Eq | BinOp::Ne)
            || ![lhs, rhs].iter().any(|&id| matches!(self.get_expr(id).0, Expr::FStr(_)))
        {
            return self.expr(Expr::Binary { op, lhs, rhs }, span);
        }
        // A normal call keeps both temporary views alive through dispatch.
        let start = self.get_expr(lhs).1;
        let base = self.expr(Expr::Ident("std/str".into()), start);
        let callee = self.expr(Expr::Field { base, name: "eq".into() }, start);
        let args = [lhs, rhs].into_iter().map(|value| CallArg { name: None, value }).collect();
        let id = self.expr(Expr::Call { callee, type_args: vec![], args }, span);
        if op == BinOp::Ne { self.expr(Expr::Unary { op: UnOp::Not, inner: id }, span) } else { id }
    }
}
