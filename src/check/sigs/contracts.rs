use super::{Arena, Checked, Decl, Expr, ExprId, FnDecl, FnSig, Module, SourceMap, Span, Stmt, StmtId, Ty};
use crate::ast::visit::Visit;
use crate::check::fx::FxMap;
use crate::span::FileId;
use std::fmt::Write;

// Source signatures include defaults, contracts and nested bodies, even in
// compile-time branches. Leave type syntax to the default no-op visitor.
enum Node { Expr(ExprId), Stmt(StmtId) }

pub(super) struct Trust<'a> {
    checked: &'a Checked,
    locals: Vec<&'a str>,
    todo: Vec<Node>,
}

impl<'a> Visit<'a> for Trust<'a> {
    fn arena(&self) -> &'a Arena { &self.checked.program.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}
    fn bind_typed(&mut self, _: &'a str, _: Option<&'a crate::ast::TypeExpr>) {}
    fn expr(&mut self, id: ExprId) { self.todo.push(Node::Expr(id)); }
    fn block(&mut self, body: &[StmtId]) { self.todo.extend(body.iter().copied().map(Node::Stmt)); }
}

impl<'a> Trust<'a> {
    pub(super) fn new(checked: &'a Checked) -> Self {
        Self { checked, locals: Vec::new(), todo: Vec::new() }
    }

    pub(super) fn signature(&mut self, f: &FnSig, decl: Option<&FnDecl>) -> (bool, bool) {
        decl.map_or((f.has_trust, f.has_arena_trust), |fd| self.decl(fd))
    }

    pub(super) fn decl(&mut self, fd: &FnDecl) -> (bool, bool) {
        self.todo.clear();
        for id in fd.params.iter().filter_map(|p| p.default) { self.expr(id); }
        self.list(&fd.reqs);
        self.list(&fd.ens);
        self.block(&fd.body);
        let mut found = false;
        while let Some(node) = self.todo.pop() {
            let arena = match node {
                Node::Stmt(id) => {
                    self.walk_block(&[id]);
                    let Stmt::Trust { is_arena, .. } = self.arena().get_stmt(id).0 else { continue };
                    *is_arena
                }
                Node::Expr(id) => {
                    let expr = self.arena().get_expr(id).0;
                    self.children(expr);
                    if let Expr::StructLit { .. } = expr { self.move_body(id); }
                    let Expr::Trust { is_arena, .. } = expr else { continue };
                    *is_arena
                }
            };
            if arena { return (true, true); }
            found = true;
        }
        (found, false)
    }

    // Only a lowered move literal owns the invoke body. Calls returning
    // the same closure type carry the result label separately.
    fn move_body(&mut self, id: ExprId) {
        let c = self.checked;
        let ty = c.ty_of(id);
        if let Ty::Struct(sid) = *c.types.get(ty) && c.types.erased_signature(ty).is_none()
            && let Some(fid) = c.types.owned_invoke(sid) {
            self.block(&c.fn_bodies[fid.0 as usize].4);
        }
    }
}

type SpanKey = (FileId, u32, u32);

fn key(span: Span) -> SpanKey { (span.file, span.start, span.end) }

pub(super) struct FnDecls<'a>(FxMap<SpanKey, &'a FnDecl>);

impl<'a> FnDecls<'a> {
    pub(super) fn new(module: &'a Module) -> Self {
        // Specialized signatures keep the original declaration span.
        let mut items = FxMap::default();
        items.reserve(module.decls.len());
        for decl in &module.decls {
            if let Decl::Fn(f) = decl { items.insert(key(f.span), f); }
        }
        Self(items)
    }

    pub(super) fn get(&self, span: Span) -> Option<&'a FnDecl> {
        self.0.get(&key(span)).copied()
    }
}

pub(super) fn clauses<'a>(
    arena: &'a Arena, reqs: &'a [ExprId], ens: &'a [ExprId], sm: &'a SourceMap,
) -> impl Iterator<Item = (&'static str, impl Iterator<Item = &'a str>)> {
    [("req", reqs), ("ens", ens)].into_iter().map(move |(key, ids)| {
        let texts = ids.iter().filter_map(move |&id| {
            let span = arena.contract_span(id);
            let file = sm.files.get(span.file.0 as usize)?;
            let text = file.src.get(span.start as usize..span.end as usize)?.trim();
            (!text.is_empty()).then_some(text)
        });
        (key, texts)
    })
}

pub(super) fn append_contracts(out: &mut String, arena: &Arena, reqs: &[ExprId], ens: &[ExprId], sm: Option<&SourceMap>) {
    let Some(sm) = sm else { return };
    for (key, texts) in clauses(arena, reqs, ens, sm) {
        for text in texts { let _ = write!(out, " {key} {text}"); }
    }
}
