//! Resolve error alias dependencies before consumers need their layouts.
use super::collect::Checker;
use super::fx::{FxMap, FxSet};
use crate::ast::{Arena, Decl, ErrSetExpr, Module, TypeExpr};
use crate::span::Span;

impl Checker<'_> {
    pub(super) fn resolve_types_and_error_aliases(&mut self, arena: &Arena, modules: &[Module]) {
        let plan = (!arena.callable_sites.is_empty()).then(|| self.prepare_err_aliases(modules, true)).flatten();
        self.resolve_types_and_consts(arena, modules, plan.as_ref());
        self.resolve_all_err_aliases(arena, modules, plan);
    }

    fn prepare_err_aliases<'m>(&self, modules: &'m [Module], callable: bool) -> Option<ErrAliasPlan<'m>> {
        if self.known_aliases.is_empty() { return None; }
        let mut nodes = Vec::new();
        let mut id_of = FxMap::default();
        for (mi, m) in modules.iter().enumerate() {
            for (di, d) in m.decls.iter().enumerate() {
                if !self.is_dup(mi, di) && let Decl::ErrAlias { name, expr, span, .. } = d {
                    id_of.insert((mi, name.as_str()), nodes.len());
                    nodes.push(AliasNode { mi, name, expr, span: *span });
                }
            }
        }
        let deps: Vec<Vec<usize>> = nodes.iter().map(|node| {
            let mut deps = Vec::new();
            let mut add = |term| {
                if let Some(target) = self.err_alias_target(node.mi, term)
                    && let Some(&id) = id_of.get(&target)
                { deps.push(id); }
            };
            alias_terms(node.expr).for_each(&mut add);
            if callable {
                for (_, ty, _) in &node.expr.payloads { callable_alias_terms(ty, &mut add); }
            }
            deps
        }).collect();
        let n = nodes.len();
        let (mut color, mut cyclic, mut in_pos) = (vec![0u8; n], vec![false; n], vec![0usize; n]);
        let (mut stack, mut order): (Vec<(usize, usize)>, Vec<usize>) = (Vec::new(), Vec::with_capacity(n));
        for root in 0..n {
            if color[root] != 0 { continue; }
            color[root] = 1;
            in_pos[root] = 0;
            stack.push((root, 0));
            while let Some((u, ti)) = stack.last_mut() {
                let u = *u;
                let Some(&v) = deps[u].get(*ti) else {
                    stack.pop();
                    color[u] = 2;
                    order.push(u);
                    continue;
                };
                *ti += 1;
                match color[v] {
                    0 => { color[v] = 1; in_pos[v] = stack.len(); stack.push((v, 0)); }
                    1 => { for &(w, _) in &stack[in_pos[v]..] { cyclic[w] = true; } }
                    _ => {}
                }
            }
        }
        Some(ErrAliasPlan { nodes, cyclic, order })
    }

    pub(super) fn step_err_aliases(&mut self, arena: &Arena, plan: &ErrAliasPlan<'_>, report: bool) -> Option<Span> {
        use std::collections::hash_map::Entry;
        for (node, &cyclic) in plan.nodes.iter().zip(&plan.cyclic) {
            if cyclic { self.err_aliases.entry((node.mi, node.name.to_owned())).or_default(); }
        }
        let mut changed = None;
        for &u in &plan.order {
            if plan.cyclic[u] { continue; }
            let AliasNode { mi, name, expr, span } = plan.nodes[u];
            let set = self.resolve_err_set_impl(arena, mi, expr, span, None, (false, report));
            match self.err_aliases.entry((mi, name.to_owned())) {
                Entry::Vacant(slot) => { slot.insert(set); changed = Some(span); }
                Entry::Occupied(mut slot) => {
                    let different = slot.get() != &set;
                    if different || report { slot.insert(set); }
                    if different { changed = Some(span); }
                }
            }
        }
        changed
    }

    fn resolve_all_err_aliases(&mut self, arena: &Arena, modules: &[Module], plan: Option<ErrAliasPlan<'_>>) {
        let Some(plan) = plan.or_else(|| self.prepare_err_aliases(modules, false)) else { return };
        for (node, &cyclic) in plan.nodes.iter().zip(&plan.cyclic) {
            let mut seen = FxSet::default();
            for term in alias_terms(node.expr) {
                if seen.insert(term) { let _ = self.lookup_err_alias_any(node.mi, term, node.span, true); }
            }
            if cyclic {
                self.diags.error("E117", node.span, format!("cyclic error alias '{}'", node.name));
            }
        }
        self.step_err_aliases(arena, &plan, true);
        for node in &plan.nodes {
            for tag in &self.err_aliases.get(&(node.mi, node.name.to_owned())).cloned().unwrap_or_default() {
                self.register_tag_checked(tag, node.span, true);
            }
        }
    }
}

#[derive(Clone, Copy)]
struct AliasNode<'a> { mi: usize, name: &'a str, expr: &'a ErrSetExpr, span: Span }

pub(super) struct ErrAliasPlan<'a> {
    nodes: Vec<AliasNode<'a>>,
    cyclic: Vec<bool>,
    order: Vec<usize>,
}

fn alias_terms(set: &ErrSetExpr) -> impl Iterator<Item = &str> {
    let mut payloads = set.payloads.iter().peekable();
    set.add.iter().enumerate().filter_map(move |(i, tag)| {
        if payloads.next_if(|p| p.0 == i).is_some() { None } else { Some(tag.as_str()) }
    }).chain(set.sub.iter().map(String::as_str))
}

fn callable_alias_terms<'a>(ty: &'a TypeExpr, add: &mut impl FnMut(&'a str)) {
    match ty {
        TypeExpr::Ptr { inner, .. } | TypeExpr::Slice { inner, .. } | TypeExpr::Array { inner, .. }
        | TypeExpr::Opt(inner) => callable_alias_terms(inner, add),
        TypeExpr::Generic { args, .. } | TypeExpr::Tuple(args) => {
            for arg in args { callable_alias_terms(arg, add); }
        }
        TypeExpr::FnPtr { params, ret } | TypeExpr::Closure { params, ret, .. } => {
            for p in params { callable_alias_terms(p, add); }
            if let Some(ret) = ret { callable_alias_terms(ret, add); }
            if let TypeExpr::Closure { owned: true, err_set: Some(set), .. } = ty {
                alias_terms(set).for_each(&mut *add);
                for (_, ty, _) in &set.payloads { callable_alias_terms(ty, add); }
            }
        }
        TypeExpr::Named(_) | TypeExpr::Qual(..) | TypeExpr::Void => {}
    }
}
