use super::{BinOp, ExprId, MatchArm, StmtId, TypeExpr, UnOp};
use crate::span::{FileId, Span};

#[derive(Debug, Clone)]
pub struct CallArg {
    pub name: Option<String>,
    pub value: ExprId,
}

#[derive(Debug, Clone)]
pub struct LitField {
    pub name: Option<String>,
    /// Byte offset of the field name or positional value in the literal's file.
    pub name_start: u32,
    pub value: ExprId,
}

impl LitField {
    pub(crate) fn key_span(&self, file: FileId, value: Span) -> Span {
        let start = self.name_start as usize;
        if let Some(n) = &self.name { return Span::new(file, start, start + n.len()); }
        if start != 0 && file == value.file && self.name_start < value.start { Span::new(file, start, start + 1) } else { value }
    }
}

#[derive(Debug, Clone)]
pub struct CatchArm {
    /// Empty for a wildcard, otherwise literal error tags sharing one body.
    pub tags: Vec<String>,
    pub is_payload: bool,
    pub bind: Option<String>,
    pub body: Vec<StmtId>,
}

#[derive(Debug, Clone)]
pub struct LambdaParam {
    pub name: String,
    pub ty: Option<TypeExpr>,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub enum FPart { Lit(Vec<u8>), Expr(ExprId, u32) }

#[derive(Debug, Clone)]
pub enum Expr {
    Int(u64),
    Float(f64),
    Bool(bool),
    Char(u8),
    Str(Vec<u8>),
    FStr(Vec<FPart>),
    None,
    Ident(String),
    DotIdent(String),
    ArrayLit(Vec<ExprId>),
    Unary {
        op: UnOp,
        inner: ExprId,
    },
    Binary {
        op: BinOp,
        lhs: ExprId,
        rhs: ExprId,
    },
    ChainedCmp {
        vals: Vec<ExprId>,
        ops: Vec<BinOp>,
    },
    InList {
        val: ExprId,
        items: Vec<ExprId>,
    },
    Call {
        callee: ExprId,
        type_args: Vec<TypeExpr>,
        args: Vec<CallArg>,
    },
    Field {
        base: ExprId,
        name: String,
    },
    Index {
        base: ExprId,
        idx: ExprId,
        checked: bool,
    },
    Slice {
        base: ExprId,
        start: Option<ExprId>,
        end: Option<ExprId>,
    },
    Cast {
        ty: TypeExpr,
        inner: ExprId,
    },
    StructLit {
        ty: Option<TypeExpr>,
        fields: Vec<LitField>,
    },
    IfExpr {
        cond_bind: Option<String>,
        cond: ExprId,
        then_body: Vec<StmtId>,
        elifs: Vec<(Option<String>, ExprId, Vec<StmtId>)>,
        else_body: Vec<StmtId>,
    },
    MatchExpr {
        scrut: ExprId,
        arms: Vec<MatchArm>,
    },
    Trust {
        is_arena: bool,
        body: Vec<StmtId>,
    },
    Try(ExprId),
    Catch {
        inner: ExprId,
        arms: Vec<CatchArm>,
        propagate: bool,
    },
    Coalesce {
        lhs: ExprId,
        rhs: ExprId,
    },
    AddrOf(ExprId),
    Deref(ExprId),
    GenericRef {
        base: ExprId,
        type_args: Vec<TypeExpr>,
    },
    Lambda {
        params: Vec<LambdaParam>,
        body: Vec<StmtId>,
        move_captures: bool,
    },
}
