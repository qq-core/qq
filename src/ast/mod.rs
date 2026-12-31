pub(crate) mod visit;
mod ops;
mod visibility;
pub use visibility::FieldDecl;
pub use ops::{AssignOp, BinOp, UnOp};

use crate::span::{FileId, Span};
use std::hash::{Hash, Hasher};
use std::sync::Arc;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct ExprId(pub u32);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct StmtId(pub u32);

#[derive(Debug, Clone, Default)]
pub struct Arena {
    pub exprs: Vec<(Expr, Span)>,
    pub stmts: Vec<(Stmt, Span)>,
    pub(crate) format_specs: std::collections::HashMap<ExprId, Span>,
    contract_spans: std::collections::HashMap<ExprId, Span>,
    pub has_payload_type: bool,
    pub callable_sites: Vec<(Span, Option<Arc<ErrSetExpr>>)>,
    pub fail_payloads: std::collections::HashMap<StmtId, ExprId>,
    pub(crate) deferred_comptime: std::collections::HashSet<ExprId>,
    pub(crate) guard_exits: std::collections::HashMap<StmtId, Span>,
    pub(crate) closure_brace_probe: bool,
    // Source keys preserve the separator through expression cloning.
    pub(crate) closure_record_colons: std::collections::HashMap<(FileId, u32), Span>,
}

impl Arena {
    pub fn expr(&mut self, e: Expr, span: Span) -> ExprId {
        let id = ExprId(self.exprs.len() as u32);
        self.exprs.push((e, span));
        id
    }

    pub fn stmt(&mut self, s: Stmt, span: Span) -> StmtId {
        let id = StmtId(self.stmts.len() as u32);
        self.stmts.push((s, span));
        id
    }

    pub fn get_expr(&self, id: ExprId) -> (&Expr, Span) {
        let (e, s) = &self.exprs[id.0 as usize];
        (e, *s)
    }

    // A compile-time branch can change the expression span without changing the format suffix.
    pub(crate) fn map_fstr(&mut self, mut parts: Vec<FPart>, mut map: impl FnMut(&mut Self, ExprId) -> ExprId) -> Expr {
        for part in &mut parts {
            let FPart::Expr(id, code) = part else { continue };
            let old = *id;
            *id = map(self, old);
            if *code != 0 && let Some(&at) = self.format_specs.get(&old) { self.format_specs.insert(*id, at); }
        }
        Expr::FStr(parts)
    }

    pub(crate) fn record_contract_span(&mut self, id: ExprId, full: Span) {
        if full != self.get_expr(id).1 { self.contract_spans.insert(id, full); }
    }

    pub(crate) fn contract_span(&self, id: ExprId) -> Span {
        self.contract_spans.get(&id).copied().unwrap_or_else(|| self.get_expr(id).1)
    }

    pub(crate) fn presence_operand(&self, lhs: ExprId, rhs: ExprId) -> Option<ExprId> {
        if matches!(self.get_expr(lhs).0, Expr::None) { Some(rhs) }
        else if matches!(self.get_expr(rhs).0, Expr::None) { Some(lhs) }
        else { None }
    }

    pub fn get_stmt(&self, id: StmtId) -> (&Stmt, Span) {
        let (st, s) = &self.stmts[id.0 as usize];
        (st, *s)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SdkAdapter {
    WinChild,
    DarwinLoader,
    DarwinPolicy,
    Mock,
    MockHooks,
    Str,
}

impl SdkAdapter {
    pub(crate) fn from_name(name: Option<&str>) -> Option<Self> {
        match name? {
            "_child_proc.qq" => Some(Self::WinChild),
            "_darwin_loader.qq" => Some(Self::DarwinLoader),
            "_tls_macos.qq" => Some(Self::DarwinPolicy),
            "mock.qq" => Some(Self::Mock),
            "_mock_hooks.qq" => Some(Self::MockHooks),
            "str.qq" => Some(Self::Str),
            _ => None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct Module {
    pub name: String,
    pub file: FileId,
    pub is_std: bool,
    pub(crate) sdk_adapter: Option<SdkAdapter>,
    pub has_pkg: bool,
    pub origin: u32,
    pub imports: Vec<ImportDecl>,
    pub decls: Vec<Decl>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ImportItems { None, All, List(Vec<(String, Span)>) }

#[derive(Debug, Clone)]
pub struct ImportDecl {
    /// Module selected by the loader. Import paths need not have unique stems.
    pub target: Option<usize>,
    pub path: String,
    /// Optional local alias (defaults to last path segment).
    pub alias: Option<String>,
    /// Optional unqualified import items (`import mod.*` or `import mod: A, B`).
    pub items: ImportItems,
    pub reexport: bool,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub struct Program {
    pub arena: Arena,
    pub modules: Vec<Module>,
}

#[derive(Debug, Clone)]
pub enum Decl {
    Const {
        is_pkg: bool,
        name: String,
        ty: Option<TypeExpr>,
        value: ExprId,
        doc: String,
        span: Span,
    },
    /// Module-level mutable global (`mut x = 0`, `mut buf byte[4096]`, `mut p *T = 0 as *T`).
    Global {
        name: String,
        ty: Option<TypeExpr>,
        value: Option<ExprId>,
        doc: String,
        span: Span,
    },
    Struct {
        is_pkg: bool,
        name: String,
        type_params: Vec<String>,
        packed: bool,
        opaque: bool,
        zero_valid: Option<Span>,
        fields: Vec<FieldDecl>,
        doc: String,
        span: Span,
    },
    Enum {
        is_pkg: bool,
        non_exhaustive: bool,
        zero_valid: Option<Span>,
        name: String,
        type_params: Vec<String>,
        variants: Vec<EnumVariant>,
        doc: String,
        span: Span,
    },
    /// Structural dynamic-dispatch interface (`iface Writer:\n write(p const *byte, n uint) int`).
    Iface {
        name: String,
        methods: Vec<IfaceMethod>,
        doc: String,
        span: Span,
    },
    ErrAlias {
        name: String,
        expr: ErrSetExpr,
        doc: String,
        span: Span,
    },
    ExternFn {
        name: String,
        link_name: Option<String>,
        params: Vec<Param>,
        ret: Option<TypeExpr>,
        effects: Vec<String>,
        reqs: Vec<ExprId>,
        ens: Vec<ExprId>,
        doc: String,
        span: Span,
    },
    Fn(FnDecl),
    Test {
        name: String,
        body: Vec<StmtId>,
        span: Span,
    },
}

#[derive(Debug, Clone)]
pub struct IfaceMethod {
    pub name: String,
    pub params: Vec<Param>,
    pub ret: Option<TypeExpr>,
    pub effects: Vec<String>,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub struct EnumVariant {
    pub name: String,
    pub fields: Vec<FieldDecl>,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub struct Param {
    pub name: String,
    pub ty: TypeExpr,
    pub use_fields: bool,
    pub default: Option<ExprId>,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub struct FnDecl {
    pub is_pkg: bool,
    pub intrinsic: Option<crate::types::Intrinsic>,
    pub recv: Option<String>,
    pub recv_type_params: Vec<String>,
    pub name: String,
    pub type_params: Vec<String>,
    pub fallible: bool,
    pub params: Vec<Param>,
    pub ret: Option<TypeExpr>,
    pub err_set: Option<ErrSetExpr>,
    pub header_ends: (u32, u32), // byte ends of the error and effect clauses
    pub effects: Vec<String>,
    pub reqs: Vec<ExprId>,
    pub ens: Vec<ExprId>,
    pub body: Vec<StmtId>,
    pub doc: String,
    pub span: Span,
}

#[derive(Debug, Clone, Default)]
pub struct ErrSetExpr {
    pub add: Vec<String>,
    pub payloads: Vec<(usize, TypeExpr, Span)>,
    pub sub: Vec<String>,
}

// Payload spans locate diagnostics and have no effect on type identity.
impl PartialEq for ErrSetExpr {
    fn eq(&self, other: &Self) -> bool {
        self.add == other.add && self.sub == other.sub
            && self.payloads.iter().map(|(i, ty, _)| (i, ty)).eq(other.payloads.iter().map(|(i, ty, _)| (i, ty)))
    }
}
impl Eq for ErrSetExpr {}
impl Hash for ErrSetExpr {
    fn hash<H: Hasher>(&self, h: &mut H) {
        self.add.hash(h); self.sub.hash(h); self.payloads.len().hash(h);
        for (i, ty, _) in &self.payloads { i.hash(h); ty.hash(h); }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum TypeExpr {
    Named(String),
    Qual(String, String),
    Generic { module: Option<String>, name: String, args: Vec<TypeExpr> },
    Ptr { is_const: bool, inner: Box<TypeExpr> },
    Slice { is_const: bool, inner: Box<TypeExpr> },
    /// Fixed array with an integer, a constant name or a layout/length property.
    Array { inner: Box<TypeExpr>, len: ArrayLen },
    Opt(Box<TypeExpr>),
    FnPtr { params: Vec<TypeExpr>, ret: Option<Box<TypeExpr>>, fallible: bool, err_set: Option<Arc<ErrSetExpr>> },
    Closure { owned: bool, fallible: bool, params: Vec<TypeExpr>, ret: Option<Box<TypeExpr>>,
        effects: Vec<String>, err_set: Option<Arc<ErrSetExpr>> },
    Tuple(Vec<TypeExpr>),
    Void,
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ArrayLen {
    Lit(u64),
    Const(String),
    Prop(String, String),
    Expr(ExprId),
}

#[derive(Debug, Clone)]
pub enum GuardAction {
    Fail(String),
    Return(Option<ExprId>),
    Break,
    Continue,
}

#[derive(Debug, Clone)]
pub enum Pattern {
    Wild,
    Bool(bool),
    Int(i128),
    Char(u8),
    Str(Vec<u8>),
    Range {
        lo: i128,
        hi: i128,
        inclusive: bool,
    },
    /// Variant or constant identifier (with optional leading `.` and optional payload bindings).
    Variant {
        name: String,
        dot: bool,
        binds: Vec<String>,
    },
    Or(Alternatives),
}

/// Keep source spans on the list so a single pattern needs no extra storage.
#[derive(Debug, Clone, Default)]
pub struct Alternatives {
    items: Vec<Pattern>,
    spans: Vec<Span>,
}

impl Alternatives {
    pub fn push(&mut self, pattern: Pattern, span: Span) {
        self.items.push(pattern);
        self.spans.push(span);
    }

    pub fn span(&self, index: usize) -> Span {
        self.spans[index]
    }
}

impl std::ops::Deref for Alternatives {
    type Target = Vec<Pattern>;

    fn deref(&self) -> &Self::Target {
        &self.items
    }
}

impl<'a> IntoIterator for &'a Alternatives {
    type Item = &'a Pattern;
    type IntoIter = std::slice::Iter<'a, Pattern>;

    fn into_iter(self) -> Self::IntoIter {
        self.items.iter()
    }
}

#[derive(Debug, Clone)]
pub struct MatchArm {
    pub pat: Pattern,
    pub body: Vec<StmtId>,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub enum Stmt {
    Assign {
        target: ExprId,
        op: AssignOp,
        value: ExprId,
    },
    IncDec {
        target: ExprId,
        inc: bool,
    },
    DeclVar {
        name: String,
        /// Absent for a contextual let binding with a required fallback exit.
        ty: Option<TypeExpr>,
        value: Option<ExprId>,
    },
    Expr(ExprId),
    Return(Option<ExprId>),
    Fail(String),
    Guard {
        cond: ExprId,
        action: GuardAction,
    },
    Break,
    Continue,
    If {
        cond_bind: Option<String>,
        cond: ExprId,
        then_body: Vec<StmtId>,
        elifs: Vec<(Option<String>, ExprId, Vec<StmtId>)>,
        else_body: Vec<StmtId>,
    },
    While {
        bind: Option<String>,
        cond: ExprId,
        invs: Vec<ExprId>,
        body: Vec<StmtId>,
    },
    ForRange {
        var: String,
        start: ExprId,
        end: ExprId,
        inclusive: bool,
        filter: Option<ExprId>,
        invs: Vec<ExprId>,
        body: Vec<StmtId>,
    },
    ForIter {
        idx_var: Option<String>,
        var: String,
        iter: ExprId,
        filter: Option<ExprId>,
        invs: Vec<ExprId>,
        body: Vec<StmtId>,
    },
    Match {
        scrut: ExprId,
        arms: Vec<MatchArm>,
    },
    Defer(Vec<StmtId>),
    Trust {
        is_arena: bool,
        body: Vec<StmtId>,
    },
    With(ExprId),
    UseBind {
        name: String,
        value: ExprId,
    },
    Unpack {
        names: Vec<String>,
        value: ExprId,
        shadow: bool,
    },
}

mod expr;
pub use expr::{CallArg, CatchArm, Expr, FPart, LambdaParam, LitField};
