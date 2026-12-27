use super::callee_name;
use super::super::peer_refs::{ModuleVisit, record_name};
use crate::ast::{
    Arena, Decl, Expr, ExprId, FieldDecl, FnDecl, ImportDecl, ImportItems, Module, StmtId, TypeExpr, visit::Visit,
};
use crate::span::Span;
use std::collections::HashMap;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Binding { Free, Bound, Raw, External }

#[derive(Clone, Copy)]
struct Record<'a> { params: &'a [String], fields: &'a [FieldDecl] }

type Opened<'a> = (Record<'a>, &'a [TypeExpr]);

// Resolve only explicit syntax. The checker decides inferred types, implicit
// fields and overloaded indexing through generic or container pointers.
pub(super) struct Scope<'a> {
    arena: &'a Arena,
    decls: &'a Module,
    modules: &'a [Module],
    module: HashMap<&'a str, (Binding, Option<&'a TypeExpr>)>,
    names: Vec<&'a str>,
    kinds: Vec<(Binding, Option<&'a TypeExpr>)>,
    opened: Vec<Opened<'a>>,
    function: Option<&'a FnDecl>,
    fields: HashMap<&'a str, Record<'a>>,
    methods: HashMap<&'a str, Vec<&'a str>>,
    lambda: Option<usize>,
    pub(super) sites: HashMap<ExprId, Binding>,
}

impl<'a> Scope<'a> {
    pub(super) fn new(arena: &'a Arena, decls: &'a Module, modules: &'a [Module]) -> Self {
        Self { arena, decls, modules, module: HashMap::new(), names: Vec::new(), kinds: Vec::new(), opened: Vec::new(),
               function: None, fields: HashMap::new(), methods: HashMap::new(), lambda: None, sites: HashMap::new() }
    }

    pub(super) fn collect(&mut self) {
        let module = self.decls;
        for decl in &module.decls {
            let (name, kind, ty) = match decl {
                Decl::Fn(f) => {
                    if let Some(recv) = &f.recv {
                        self.methods.entry(recv).or_default().push(&f.name);
                        continue;
                    }
                    (&f.name, Binding::Bound, None)
                }
                Decl::Struct { name, type_params, fields, .. } => {
                    self.fields.insert(name, Record { params: type_params, fields });
                    continue;
                }
                Decl::ExternFn { name, .. } => (name, Binding::External, None),
                Decl::Global { name, ty, value, .. } => {
                    let ty = ty.as_ref().or_else(|| value.and_then(|e| self.literal_type(e)));
                    (name, self.typed(ty), ty)
                }
                Decl::Const { name, ty, value, .. } => {
                    let ty = ty.as_ref().or_else(|| self.literal_type(*value));
                    (name, self.typed(ty), ty)
                }
                _ => continue,
            };
            self.module.insert(name, (kind, ty));
        }
        self.declarations(module);
    }

    fn type_param(&self, name: &str) -> bool {
        self.function.is_some_and(|f| {
            f.type_params.iter().chain(self.decls.receiver_params(f)).any(|n| n == name)
        })
    }

    fn typed(&self, ty: Option<&TypeExpr>) -> Binding {
        let Some(TypeExpr::Ptr { inner, .. }) = ty else { return Binding::Bound };
        match inner.as_ref() {
            TypeExpr::Named(n) | TypeExpr::Qual(_, n) if n == "Buf" => Binding::Bound,
            TypeExpr::Generic { name, .. } if name == "Vec" => Binding::Bound,
            TypeExpr::Named(n) if self.type_param(n) => Binding::Bound,
            _ => Binding::Raw,
        }
    }

    fn sdk_container(&self, ty: &TypeExpr) -> bool {
        let (owner, name, path) = match ty {
            TypeExpr::Generic { module, name, args } if name == "Vec" && args.len() == 1 => {
                (module.as_deref(), name, "std/vec")
            }
            TypeExpr::Named(name) if name == "Buf" && !self.type_param(name) => (None, name, "std/str"),
            TypeExpr::Qual(owner, name) if name == "Buf" => (Some(owner.as_str()), name, "std/str"),
            _ => return false,
        };
        // Standalone package scans have no targets and std/ imports are reserved in mounted packages.
        let sdk = |imp: &ImportDecl| {
            imp.path.strip_suffix(".qq").unwrap_or(&imp.path) == path
                && imp.target.is_none_or(|i| self.modules.get(i).is_some_and(|m| m.is_std))
        };
        if let Some(owner) = owner {
            let mut imports = self.decls.imports.iter().filter(|imp| {
                let stem = imp.path.rsplit('/').next().unwrap_or_default();
                imp.alias.as_deref().unwrap_or_else(|| stem.strip_suffix(".qq").unwrap_or(stem)) == owner
            });
            return imports.next().is_some_and(|imp| sdk(imp) && imports.all(sdk));
        }
        if self.decls.decls.iter().any(|d| matches!(d,
            Decl::Struct { name: n, .. } | Decl::Enum { name: n, .. } | Decl::Iface { name: n, .. } if n == name)) {
            return false;
        }
        // Selective imports outrank wildcards. Without either, the type is from the prelude.
        let mut selected = None;
        let mut prelude = true;
        for imp in &self.decls.imports {
            match &imp.items {
                ImportItems::All => prelude &= sdk(imp),
                ImportItems::List(items) if items.iter().any(|(n, _)| n == name) => {
                    selected = Some(selected.unwrap_or(true) && sdk(imp));
                }
                _ => {}
            }
        }
        selected.unwrap_or(prelude)
    }

    fn opened_type(&self, ty: &'a TypeExpr) -> Option<Opened<'a>> {
        let record = *self.fields.get(record_name(ty)?)?;
        let ty = if let TypeExpr::Ptr { inner, .. } = ty { inner.as_ref() } else { ty };
        let args = match ty {
            TypeExpr::Generic { args, .. } if args.len() == record.params.len() => args.as_slice(),
            _ => &[],
        };
        Some((record, args))
    }

    fn opened_field(&self, (record, args): Opened<'a>, name: &str) -> Option<Binding> {
        let ty = &record.fields.iter().find(|f| f.name == name)?.ty;
        if !args.is_empty() && let TypeExpr::Ptr { inner, .. } = ty
            && let TypeExpr::Named(param) = inner.as_ref()
            && let Some(slot) = record.params.iter().position(|p| p == param)
            && self.sdk_container(&args[slot]) {
            return Some(Binding::Bound);
        }
        Some(self.typed(Some(ty)))
    }

    fn lookup(&self, name: &str) -> Binding {
        if let Some(i) = self.names.iter().rposition(|n| *n == name) { return self.kinds[i].0; }
        for &opened in self.opened.iter().rev() {
            if let Some(kind) = self.opened_field(opened, name) { return kind; }
        }
        if self.lambda.is_none() && let Some(f) = self.function {
            for p in f.params.iter().rev().filter(|p| p.use_fields) {
                let Some(opened) = self.opened_type(&p.ty) else { return Binding::Bound };
                if let Some(kind) = self.opened_field(opened, name) { return kind; }
            }
            if let Some(recv) = f.recv.as_deref() {
                if let Some(record) = self.fields.get(recv)
                    && let Some(kind) = self.opened_field((*record, &[]), name) {
                    return kind;
                }
                if self.methods.get(recv).is_some_and(|ms| ms.contains(&name)) { return Binding::Bound; }
            }
        }
        self.module.get(name).map_or(Binding::Free, |(kind, _)| *kind)
    }
}

impl<'a> ModuleVisit<'a> for Scope<'a> {
    fn function(&mut self, f: &'a FnDecl) {
        self.function = Some(f);
    }

    fn end_decl(&mut self) {
        self.function = None;
    }
}

impl<'a> Visit<'a> for Scope<'a> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.names }

    fn bind_typed(&mut self, name: &'a str, ty: Option<&'a TypeExpr>) {
        if name == "_" { return; }
        // Visit restores the name stack on scope exit. Discard stale types before reusing a slot.
        self.kinds.truncate(self.names.len());
        self.kinds.push((self.typed(ty), ty));
        self.names.push(name);
    }

    fn assign(&mut self, name: &'a str) { self.assign_typed(name, None); }

    fn assign_typed(&mut self, name: &'a str, ty: Option<&'a TypeExpr>) {
        if matches!(self.lookup(name), Binding::Free | Binding::External) { self.bind_typed(name, ty); }
    }

    fn block(&mut self, body: &[StmtId]) {
        let mark = self.opened.len();
        self.walk_block(body);
        self.opened.truncate(mark);
    }

    fn open_fields(&mut self, id: ExprId) {
        let id = match self.arena.get_expr(id).0 { Expr::AddrOf(e) => *e, _ => id };
        if matches!(self.arena.get_expr(id).0, Expr::Ident(n) if n == "self") {
            if let Some(record) = self.function.and_then(|f| self.fields.get(f.recv.as_deref()?)) {
                self.opened.push((*record, &[]));
            }
            return;
        }
        let ty = match self.arena.get_expr(id).0 {
            Expr::Ident(n) => match self.names.iter().rposition(|s| *s == n) {
                Some(i) => self.kinds[i].1,
                None => self.module.get(n.as_str()).and_then(|(_, ty)| *ty),
            },
            _ => self.literal_type(id),
        };
        if let Some(opened) = ty.and_then(|ty| self.opened_type(ty)) { self.opened.push(opened); }
    }

    fn unpack(&mut self, name: &'a str) {
        // Tuple assignment updates this function's locals and shadows outer bindings.
        if !self.names[self.lambda.unwrap_or(0)..].contains(&name) { self.bind(name); }
    }

    fn expr(&mut self, id: ExprId) {
        let expr = self.arena.get_expr(id).0;
        if matches!(expr, Expr::Lambda { .. }) {
            let outer = self.lambda.replace(self.names.len());
            let fields = std::mem::take(&mut self.opened);
            self.children(expr);
            self.opened = fields;
            self.lambda = outer;
            return;
        }
        let kind = match expr {
            Expr::Call { callee, .. } => callee_name(self.arena, self.arena.get_expr(*callee).0)
                .map_or(Binding::Free, |(owner, name)| self.lookup(owner.unwrap_or(name))),
            Expr::Index { base, .. } | Expr::Slice { base, .. } => match self.arena.get_expr(*base).0 {
                Expr::Ident(n) => self.lookup(n),
                Expr::Cast { ty, .. } => self.typed(Some(ty)),
                _ => Binding::Free,
            },
            _ => Binding::Free,
        };
        if kind != Binding::Free { self.sites.insert(id, kind); }
        self.children(expr);
    }
}

pub(super) fn symbol_at(module: &Module, at: Span) -> String {
    for d in &module.decls {
        let (span, name, recv) = match d {
            Decl::Fn(f) => (f.span, &f.name, f.recv.as_deref()),
            Decl::Global { name, span, .. } | Decl::Const { name, span, .. }
            | Decl::Test { name, span, .. } | Decl::ExternFn { name, span, .. } => (*span, name, None),
            _ => continue,
        };
        if span.start <= at.start && at.start < span.end {
            return recv.map_or_else(|| name.clone(), |r| format!("{r}.{name}"));
        }
    }
    module.name.clone()
}
