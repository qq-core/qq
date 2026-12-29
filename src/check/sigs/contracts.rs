use super::{Arena, Decl, ExprId, FnDecl, Module, SourceMap, Span};
use crate::check::fx::FxMap;
use crate::span::FileId;
use std::fmt::Write;

type SpanKey = (FileId, u32, u32);

fn key(span: Span) -> SpanKey { (span.file, span.start, span.end) }

pub(super) struct FnContracts<'a>(FxMap<SpanKey, &'a FnDecl>);

impl<'a> FnContracts<'a> {
    pub(super) fn new(module: &'a Module, sm: Option<&SourceMap>) -> Self {
        // Specialized signatures keep the original declaration span.
        let mut items = FxMap::default();
        if sm.is_some() {
            for decl in &module.decls {
                if let Decl::Fn(f) = decl && !(f.reqs.is_empty() && f.ens.is_empty()) {
                    items.insert(key(f.span), f);
                }
            }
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
