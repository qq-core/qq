//! Track partial cleanup of embedded owning values in indexed storage.
use super::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
enum StorageBase { Place(u32), Element(u32) }

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub(super) struct StorageRef { base: StorageBase, tail: u32 }
impl StorageRef {
    pub(super) fn place(pid: u32) -> Self { Self { base: StorageBase::Place(pid), tail: 0 } }
    // A returned element starts at the caller's field. Both forms can have a field suffix.
    pub(super) fn element(index: Option<u32>) -> Self {
        Self { base: StorageBase::Element(index.and_then(|i| i.checked_add(1)).unwrap_or(0)), tail: 0 }
    }
    pub(super) fn prefix(self, cfg: &Scfg, target: u64) -> u64 {
        match self.base { StorageBase::Place(pid) => place_key(cfg, pid), StorageBase::Element(_) => target }
    }
    pub(super) fn root(self, cfg: &Scfg, target: u64) -> u64 {
        match self.base {
            StorageBase::Place(pid) => root_key(cfg, pid),
            StorageBase::Element(_) => root_only(target),
        }
    }
    fn base(self, target: u64) -> u64 {
        match self.base { StorageBase::Place(_) => root_only(target), StorageBase::Element(_) => target }
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
enum StorageStep { Field(u32), Index(Option<u64>) }
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct PartialClose { pub(super) owner: u64, path: Vec<StorageStep>, pub(super) span: ScfgSpan }

pub(super) fn projections(cfg: &Scfg, pid: u32) -> &[ScfgProjection] {
    cfg.places.get(pid as usize).map_or(&[], |p|
        &cfg.projections[p.projection_start as usize..(p.projection_start + p.projection_len) as usize])
}
fn append_fields(c: &Checked, mut reference: StorageRef, tail: &[ScfgProjection]) -> Option<StorageRef> {
    for p in tail {
        match p.kind {
            SC_PROJ_DEREF => continue,
            SC_PROJ_FIELD if !matches!(c.types.get(c.ty_of(ExprId(p.origin_expr))), Ty::Ptr { .. }) => {
                let key = compose_field(u64::from(reference.tail) << 24, u64::from(p.value));
                if saturated_path(key) { return None; }
                reference.tail = field_tag(key) as u32;
            }
            _ => return None,
        }
    }
    Some(reference)
}

// An incoming path is stable while the parameter binding cannot change.
pub(super) fn stable_parameter(cfg: &Scfg, root: u64) -> bool {
    root_kind(root) == SC_ROOT_PARAM && !cfg.ops.iter().any(|o|
        (o.kind == SC_BORROW && place_key(cfg, o.place) == root) || place_key(cfg, o.dst) == root
        || o.kind == SC_SWAP && (place_key(cfg, o.src) == root || place_key(cfg, o.place) == root))
}

// A slice assignment can change the bounds without changing the backing.
// Keep only the saved descriptor live. Slot addresses and other loans still expire.
pub(super) fn slice_window(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, dst: u64, src: u64) -> Option<u64> {
    if st.saturated || st.trust != 0 || op.subkind != 1 || saturated_path(dst) { return None; }
    let root = root_only(dst);
    if root_kind(root) != SC_ROOT_PARAM || root_kind(src) != SC_ROOT_TEMP || src != root_only(src) { return None; }
    let p = cfg.places.get(op.dst as usize)?;
    if p.projection_len != 1 || p.root == 0 || p.root as usize > cfg.function(c)?.params.len() { return None; }
    let pr = cfg.projections.get(p.projection_start as usize)?;
    let id = ExprId(pr.origin_expr);
    if pr.kind != SC_PROJ_FIELD || !matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) { return None; }
    let ty = c.ty_of(id);
    if !matches!(c.types.get(ty), Ty::Slice { .. }) || expr_ty(c, op.origin_expr)? != ty { return None; }
    let Expr::Field { base, .. } = c.program.arena.get_expr(id).0 else { return None };
    if !matches!(c.program.arena.get_expr(*base).0, Expr::Ident(_))
        || !matches!(c.types.get(c.ty_of(*base)), Ty::Ptr { .. })
        || alias::expr_key(c, cfg, *base, 0) != root || st.is_addressed(root) { return None; }
    let rhs = ExprId(op.origin_expr);
    let item = match c.program.arena.get_expr(rhs).0 { Expr::Slice { base, .. } => *base, _ => rhs };
    if c.ty_of(item) != ty { return None; }
    let key = alias::expr_key(c, cfg, item, 0);
    let expr = c.program.arena.get_expr(item).0;
    let local = root_kind(key) == SC_ROOT_LOCAL && root_only(key) == key && matches!(expr, Expr::Ident(_));
    let (mut backing, mut prev, mut saved) = (None, None, false);
    for d in &st.deps {
        if d.place == root { return None; }
        if d.place != src && d.place != dst && !(local && d.place == key) { continue; }
        if d.generation != 0 || d.address || d.conditional || d.epoch || d.carried || d.kind > 1
            || d.storage.is_some() { return None; }
        if d.place == src {
            if backing.replace(d.target).is_some() { return None; }
        } else if d.place == dst {
            if prev.replace(d.target).is_some() { return None; }
        } else {
            if saved || d.target != dst { return None; }
            saved = true;
        }
    }
    let backing = backing?;
    if !stable_parameter(cfg, root) { return None; }
    if backing == dst && prev.is_none() {
        if saved && !st.is_addressed(key) { return Some(key); }
        if key == dst && let Expr::Field { base: from, .. } = expr
            && matches!(c.program.arena.get_expr(*from).0, Expr::Ident(_))
            && alias::expr_key(c, cfg, *from, 0) == root { return Some(src); }
    }
    (prev == Some(backing) && key == backing && copy::incoming_parameter(c, cfg, st, item, key)).then_some(src)
}

// An unchanged parameter can carry a slice in a field. Keep its field
// prefix for both an address of the element and a direct close.
fn slice_index(c: &Checked, cfg: &Scfg, pid: u32) -> Option<u64> {
    let (p, fields) = projections(cfg, pid).split_last()?;
    if p.kind != SC_PROJ_INDEX || fields.iter().any(|p| p.kind != SC_PROJ_FIELD) { return None; }
    let (Expr::Index { base, .. }, _) = c.program.arena.exprs.get(p.origin_expr as usize)? else { return None; };
    let (Expr::Int(index), _) = c.program.arena.exprs.get(p.value as usize)? else { return None; };
    (matches!(c.types.get(c.ty_of(*base)), Ty::Slice { .. }) && stable_parameter(cfg, root_key(cfg, pid)))
        .then_some(*index)
}

pub(super) fn references(c: &Checked, cfg: &Scfg, st: &State, pid: u32) -> Vec<(u64, StorageRef)> {
    let mut refs = owned_references(c, cfg, st, pid);
    if refs.is_empty() && let Some(index) = slice_index(c, cfg, pid) {
        refs.push((place_key(cfg, pid), StorageRef::element(u32::try_from(index).ok())));
    }
    refs
}

fn owned_references(c: &Checked, cfg: &Scfg, st: &State, pid: u32) -> Vec<(u64, StorageRef)> {
    let ps = projections(cfg, pid);
    let root = root_key(cfg, pid);
    if root == u64::MAX { return vec![]; }
    if !ps.iter().any(|p| p.kind == SC_PROJ_INDEX) && !st.deps.iter().any(|d| d.storage.is_some()) { return vec![]; }
    let mut prefix = root;
    let mut found = Vec::new();
    for i in 0..=ps.len() {
        let mut expression = ps.get(i.saturating_sub(1)).map(|p| ExprId(p.origin_expr));
        if i == 0 {
            while let Some(id) = expression {
                expression = match c.program.arena.exprs.get(id.0 as usize).map(|(e, _)| e) {
                    Some(Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Deref(base)) => Some(*base),
                    _ => break,
                };
            }
            if expression.is_none() { expression = cfg.expr_places.iter().find_map(|(&id, &p)|
                (place_key(cfg, p) == root && projections(cfg, p).is_empty()).then_some(ExprId(id))); }
        }
        let pointer = expression.is_some_and(|id| matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. }));
        let matches: Vec<_> = st.deps.iter().filter(|d| pointer && d.place == prefix && d.physical() && d.generation == 0).filter_map(|d|
            append_fields(c, d.storage?, &ps[i..]).map(|reference| (reference.base(d.target), reference))).collect();
        if !matches.is_empty() { found = matches; }
        let Some(p) = ps.get(i) else { break };
        match p.kind { SC_PROJ_FIELD => prefix = compose_field(prefix, u64::from(p.value)), SC_PROJ_DEREF => {}, _ => break }
    }
    if !found.is_empty() { found.sort_unstable(); found.dedup(); return found; }
    let indices: Vec<_> = ps.iter().filter(|p| p.kind == SC_PROJ_INDEX).collect();
    if indices.len() != 1 || ps.iter().any(|p| p.kind == SC_PROJ_DEREF
        || p.kind == SC_PROJ_FIELD && matches!(c.types.get(c.ty_of(ExprId(p.origin_expr))), Ty::Ptr { .. })) { return vec![]; }
    let Some((Expr::Index { base, .. }, _)) = c.program.arena.exprs.get(indices[0].origin_expr as usize) else { return vec![] };
    if matches!(c.types.get(c.ty_of(ExprId(indices[0].origin_expr))), Ty::Ptr { .. }) { return vec![]; }
    let ty = c.ty_of(*base);
    if !matches!(c.types.get(ty), Ty::Array { .. }) && c.vec_buf_elem(ty).is_none() { return vec![]; }
    let mut expression = *base;
    while let Expr::Field { base, .. } = c.program.arena.get_expr(expression).0 { expression = *base; }
    match c.types.get(c.ty_of(expression)) {
        Ty::Slice { .. } => return vec![],
        // An inline array keeps the same path through a stable pointer parameter.
        // Rebinding the pointer selects different storage.
        Ty::Ptr { .. } if !matches!(c.types.get(ty), Ty::Array { .. }) || !stable_parameter(cfg, root) =>
        {
            return vec![];
        }
        _ => {}
    }
    vec![(root, StorageRef::place(pid))]
}

fn storage_path(c: &Checked, cfg: &Scfg, owner: u64, reference: StorageRef) -> Vec<StorageStep> {
    let mut path: Vec<_> = match reference.base {
        StorageBase::Element(step) => element_path(owner, step.checked_sub(1).map(u64::from)),
        StorageBase::Place(pid) => projections(cfg, pid).iter().filter_map(|p| match p.kind {
            SC_PROJ_FIELD => Some(StorageStep::Field(p.value)),
            SC_PROJ_INDEX => Some(StorageStep::Index(match c.program.arena.exprs.get(p.value as usize) {
                Some((Expr::Int(n), _)) => Some(*n), _ => None,
            })),
            _ => None,
        }).collect(),
    };
    if reference.tail != 0 { path.extend(field_path(u64::from(reference.tail) << 24)); }
    path
}
fn path_prefix(a: &[StorageStep], b: &[StorageStep]) -> bool {
    a.len() <= b.len() && a.iter().zip(b).all(|(a, b)| match (a, b) {
        (StorageStep::Field(a), StorageStep::Field(b)) => a == b,
        (StorageStep::Index(a), StorageStep::Index(b)) => a.is_none() || b.is_none() || a == b,
        _ => false,
    })
}

fn field_path(key: u64) -> Vec<StorageStep> {
    let mut fields = Vec::new(); let mut tag = field_tag(key);
    while tag != 0 {
        fields.push(StorageStep::Field(last_field(tag) as u32));
        tag = parent_tag(tag);
    }
    fields.reverse();
    fields
}

pub(super) fn closed_target(st: &State, key: u64) -> Option<ScfgSpan> {
    if key == u64::MAX || st.partial_closed.is_empty() { return None; }
    let fields = field_path(key);
    st.partial_closed.iter().find(|e| e.owner == root_only(key)
        && ((key & (1 << 52) != 0) || path_prefix(&fields, &e.path))).map(|e| e.span)
}

fn record(c: &Checked, cfg: &Scfg, st: &mut State, owner: u64,
    path: Vec<StorageStep>, span: ScfgSpan, prior: usize) -> Option<ScfgSpan> {
    // Unknown returns borrow the enclosing storage. A fixed index separates siblings.
    let mut hit = false;
    for d in &mut st.deps {
        if d.generation != 0 || !d.closes_target() || root_only(d.target) != owner { continue; }
        let prefix = match d.storage {
            Some(reference) => storage_path(c, cfg, d.target, reference),
            None => field_path(d.target),
        };
        // An enclosing address survives a change strictly inside its referent.
        if d.address && d.storage.is_none() && prefix.len() < path.len() { continue; }
        if path_prefix(&prefix, &path) || path_prefix(&path, &prefix) {
            d.invalidate(st.current_op);
            hit = true;
        }
    }
    if hit { let _ = add_event(&mut st.inval, owner, span); }
    let previous = st.partial_closed[..prior].iter().find(|e| e.owner == owner
        && (path_prefix(&e.path, &path) || path_prefix(&path, &e.path))).map(|e| e.span);
    if !st.partial_closed.iter().any(|e| e.owner == owner && e.path == path) {
        st.partial_closed.push(PartialClose { owner, path, span });
    }
    previous
}

fn element_path(key: u64, index: Option<u64>) -> Vec<StorageStep> {
    let mut path = field_path(key);
    path.push(StorageStep::Index(index));
    path
}

pub(super) fn close_index(c: &Checked, cfg: &Scfg, st: &mut State, key: u64, index: Option<u64>,
    span: ScfgSpan, prior: usize) -> Option<ScfgSpan> {
    record(c, cfg, st, root_only(key), element_path(key, index), span, prior)
}

pub(super) fn bind(st: &mut State, dst: u64, refs: &[(u64, StorageRef)]) {
    if refs.is_empty() { return; }
    let old = st.deps.clone();
    for &(owner, reference) in refs {
        let matching: Vec<_> = old.iter().copied()
            .filter(|d| d.place == dst && reference.base(d.target) == owner).collect();
        swap_retain(&mut st.deps, |d| d.place != dst || reference.base(d.target) != owner || d.storage.is_some());
        if matching.is_empty() {
            let _ = add_dep(st, Dep { place: dst, target: owner, kind: 1, storage: Some(reference), ..Dep::default() });
        } else { for d in matching { let _ = add_dep(st, Dep { storage: Some(reference), ..d }); } }
    }
}

pub(super) fn close(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) -> bool {
    let refs = owned_references(c, cfg, st, op.place);
    let owned = !refs.is_empty();
    if !owned && let Some(index) = slice_index(c, cfg, op.place) {
        let key = place_key(cfg, op.place);
        if let Some(previous) = close_index(c, cfg, st, key, Some(index), op.span, st.partial_closed.len())
            && emit_it && st.trust == 0 {
            emit(out, diag(DIAG_DBL_CLOSE, cfg, root_only(key), op.span, ScfgSpan::default(), previous));
        }
    }
    // All alternatives at a join describe one operation.
    let prior = st.partial_closed.len();
    for (owner, reference) in refs {
        // An alias of an array element does not disarm the caller's cleanup.
        let slot = (owner & 0x00ff_ffff) as usize;
        if reference.base != StorageBase::Place(op.place) && root_kind(owner) == SC_ROOT_PARAM && slot > 0
            && cfg.function(c).is_some_and(|f| slot <= f.params.len()) {
            if emit_it && st.trust == 0 {
                emit(out, diag(DIAG_CAPTURE_ELEMENT, cfg, owner, op.span, ScfgSpan::default(), ScfgSpan::default()));
            }
            continue;
        }
        let path = storage_path(c, cfg, owner, reference);
        let previous = record(c, cfg, st, root_only(owner), path, op.span, prior);
        if let Some(previous) = previous && emit_it && st.trust == 0 {
            emit(out, diag(DIAG_DBL_CLOSE, cfg, root_only(owner), op.span, ScfgSpan::default(), previous));
        }
    }
    // A joined pointer can also select an ordinary field.
    let key = place_key(cfg, op.place);
    owned && !st.deps.iter().any(|d| d.place == key && d.storage.is_none() && d.closes_target() && d.conditional)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::{Arena, Program};
    use crate::span::{DiagBag, SourceMap};

    fn storage_findings(operation: &str) -> Vec<Diag> {
        let source = format!("struct Leaf: n uint\nLeaf.close(): _=n\nstruct Wrap: item,other Leaf\nstruct Record: w Wrap\nstruct Link: p *Record\nf() {{ use v=[Record{{Wrap{{Leaf{{1}},Leaf{{2}}}}}},Record{{Wrap{{Leaf{{3}},Leaf{{4}}}}}}]; q=&v[0]; {operation} }}\n");
        let mut sm = SourceMap::new();
        let file = sm.add("storage.qq", None, source.clone());
        let mut diags = DiagBag::default();
        let mut arena = Arena::default();
        let tokens = crate::lexer::lex(file, &source, &mut diags);
        let module = crate::parser::parse_module("storage".into(), file, &tokens, &mut arena, &mut diags);
        let c = crate::check::check(Program { arena, modules: vec![module] }, &sm, &mut diags);
        assert!(diags.items.iter().all(|d| d.code.starts_with("E12") || d.code.starts_with("E13")), "{}", diags.render_json(&sm));
        let facts = Facts::new(&c);
        let sum = super::super::super::summary::build_summaries(&c, &sm, &facts);
        let sig = c.fns.iter().find(|f| f.name == "f").unwrap();
        let body = &c.fn_bodies.iter().find(|(fid, ..)| *fid == sig.id).unwrap().4;
        let cfg = super::super::super::lower_fn(&c, &sm, &facts, sig, body);
        solve_cfg(&c, &cfg, &sum, &facts).diags
    }

    #[test]
    fn owned_storage_cleanup_tracks_paths_and_replacement() {
        for close in ["drop_val(&q.w.item)", "q.w.item.close()", "(*q).w.item.close()", "h=Link{q}; h.p.w.item.close()"] {
            assert!(storage_findings(close).iter().any(|d| d.kind == DIAG_DBL_CLOSE), "{close}");
        }
        assert!(storage_findings("q.w.item=Leaf{5}; _=q.w.other.n").is_empty());
        assert!(storage_findings("drop_val(&q.w.item); drop_val(&v)").iter().any(|d| d.kind == DIAG_DBL_CLOSE));
        for operation in ["trust { drop_val(&q.w.item); q.w.item=Leaf{5} }", "trust { q.w.item.close(); q.w.item=Leaf{5} }; _=q.w.other.n",
            "drop_val(&q.w.item); q.w.item=Leaf{5}", "drop_val(&q.w.item); q.w.other=Leaf{5}", "r=&v[1]; drop_val(&q.w.item); r.w.item=Leaf{5}"] {
            assert!(storage_findings(operation).iter().any(|d| d.kind == DIAG_DBL_CLOSE), "{operation}");
        }
    }

}
