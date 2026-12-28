//! Apply direct parameter field effects without invalidating siblings.
use super::*;

// A single record literal makes the returned field map explicit.
fn literal(c: &Checked, eid: u32) -> Option<(usize, ExprId)> {
    use crate::ast::Stmt;
    let ExprRes::Fn(fid) = super::super::super::summary::resolved_call(c, eid)? else { return None };
    let index = fid.0 as usize;
    let sig = &c.fns[index];
    let (id, _, reqs, ensures, body) = c.fn_bodies.get(index)?;
    if id != fid || sig.recv.is_some() || sig.recv_enum.is_some() || !reqs.is_empty() || !ensures.is_empty()
        || sig.fallible || !sig.errs.is_empty() || sig.has_trust || sig.has_arena_trust { return None; }
    let [stmt] = body.as_slice() else { return None };
    let (Stmt::Expr(e) | Stmt::Return(Some(e))) = *c.program.arena.get_stmt(*stmt).0 else { return None };
    (sig.ret == c.ty_of(e) && matches!(c.program.arena.get_expr(e).0, Expr::StructLit { .. })).then_some((index, e))
}

// Sibling initializers cannot redirect an earlier return or rebind a parameter.
fn inert(c: &Checked, mut id: ExprId) -> bool {
    loop {
        match *c.program.arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) => return true,
            Expr::Ident(_) => return matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
            Expr::Field { base, .. } => id = base,
            _ => return false,
        }
    }
}

fn empty_record(c: &Checked, id: ExprId) -> bool {
    let Some((fid, e)) = literal(c, id.0) else { return false };
    c.fns[fid].params.is_empty() && matches!(c.program.arena.get_expr(e).0,
        Expr::StructLit { fields, .. } if fields.is_empty())
}

// Validate every returned loan before installing any. A mixed record can
// contain a view derived from the very same parameter as its pointer field.
pub(super) fn returned_record(
    c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, op: ScfgOp,
    cs: &super::super::super::summary::FnSummary, dst: u64,
) -> bool {
    if cs.ret_b == 0 || cs.ret_all || cs.wide != 0 || cs.glob_all || st.saturated || st.trust != 0
        || cs.ret_a | cs.mut_p | cs.scalar_mut | cs.close_p | cs.close_borrow | cs.reset_p | cs.invoke_p
            | cs.glob_p | cs.glob_mut != 0 { return false; }
    let Some(ty) = expr_ty(c, op.origin_expr) else { return false };
    let Ty::Struct(sid) = *c.types.get(ty) else { return false };
    let Some((fid, e)) = literal(c, op.origin_expr) else { return false };
    let sig = &c.fns[fid];
    if sig.ret != ty || sig.params.len() > 62 { return false; }
    let Expr::StructLit { fields, .. } = c.program.arena.get_expr(e).0 else { return false };
    let record = &c.types.structs[sid.0 as usize];
    let mut mask = 0;
    let mut inputs = Vec::new();
    for (i, field) in fields.iter().enumerate() {
        let Some(k) = field.name.as_ref().map_or(Some(i), |name| record.field_index(name)) else { return false };
        let Some(f) = record.fields.get(k) else { return false };
        let v = field.value;
        if !matches!(c.types.get(f.ty), Ty::Ptr { .. }) {
            if !facts.escape(f.ty) && !facts.owns(f.ty) && inert(c, v) { continue; }
            if c.ty_of(v) == f.ty && empty_record(c, v) { continue; }
            return false;
        }
        if k >= 31 || c.ty_of(v) != f.ty || !matches!(c.program.arena.get_expr(v).0, Expr::Ident(_)) {
            return false;
        }
        let Some(ExprRes::Local(name)) = c.expr_res.get(&v) else { return false };
        let Some(pi) = sig.param_index(name) else { return false };
        if sig.params[pi].1 != f.ty || sig.default_of(pi).is_some() { return false; }
        let (src, Some(arg)) = slot(c, cfg, op, (pi + 1) as u32) else { return false };
        if src == SC_NO || c.ty_of(arg) != f.ty
            || !matches!(c.program.arena.get_expr(arg).0, Expr::Ident(_) | Expr::AddrOf(_)) { return false; }
        let key = place_key(cfg, src);
        // The ordinary transfer also follows backing retained by a slot or a table.
        if assign::view_slot(c, st, key, arg).is_some() || reach::vector_payload(c, f.ty, ty, true) {
            return false;
        }
        let mut deps = st.source_deps(key);
        let Some(d) = deps.next() else { return false };
        if deps.next().is_some() || !d.address || d.conditional || d.generation != 0 || d.storage.is_some()
            || !d.physical() || d.target & (1 << 52) != 0 { return false; }
        mask |= 1 << (pi + 1);
        inputs.push((src, k));
    }
    if mask != cs.ret_b { return false; }
    for (src, k) in inputs {
        prop_slot(cfg, st, dst, src, op.span, 0, false, true);
        prop_slot(cfg, st, compose_field(dst, k as u64), src, op.span, 0, false, true);
    }
    true
}

// Check the entire body so deferred writes and nested calls retain broad effects.
fn pushed_vector(c: &Checked, eid: u32, param: usize, nested: bool) -> Option<ExprId> {
    let ExprRes::Fn(fid) = super::super::super::summary::resolved_call(c, eid)? else { return None };
    let sig = &c.fns[fid.0 as usize];
    let (id, _, reqs, ensures, body) = c.fn_bodies.get(fid.0 as usize)?;
    let [stmt] = body.as_slice() else { return None };
    if id != fid || sig.recv.is_some() || sig.recv_enum.is_some() || !reqs.is_empty() || !ensures.is_empty()
        || sig.params.len() > 62 || param >= sig.params.len() || sig.fallible || !sig.errs.is_empty() { return None; }
    for (i, &(_, ty, _)) in sig.params.iter().enumerate() {
        if sig.default_of(i).is_some() || (i != param && ty != c.types.str_ && !is_scalar_ty(c, ty)) { return None; }
    }
    let expr = |e| c.program.arena.get_expr(e).0;
    let crate::ast::Stmt::Expr(call) = c.program.arena.get_stmt(*stmt).0 else { return None };
    let Expr::Call { callee, args, .. } = expr(*call) else { return None };
    let Expr::Field { base: field, ref name } = *expr(*callee) else { return None };
    let Expr::Field { base, .. } = *expr(field) else { return None };
    let ExprRes::FieldAccess(_, i) = c.expr_res.get(&field)? else { return None };
    let (sid, false, elem) = c.vec_buf_elem(c.ty_of(field))? else { return None };
    let push = &c.fns[direct_call_id(c, call.0)? as usize];
    if *i >= 31 || name != "push" || !is_scalar_ty(c, elem) || push.recv != Some(sid)
        || push.module != c.types.structs[sid.0 as usize].module { return None; }
    let pointer = |e| matches!(c.types.get(c.ty_of(e)), Ty::Ptr { is_const: false, .. });
    let root = if nested {
        let Expr::Field { base: root, .. } = *expr(base) else { return None };
        if !matches!(c.expr_res.get(&base), Some(ExprRes::FieldAccess(..))) || !pointer(base)
            || sig.has_trust || sig.has_arena_trust
            || crate::check::safety_util::std_short_name(&c.program.modules, push.module) != Some("vec") {
            return None;
        }
        root
    } else { base };
    if !pointer(root) || !matches!(c.expr_res.get(&root), Some(ExprRes::Local(n)) if *n == sig.params[param].0) {
        return None;
    }
    let [arg] = args.as_slice() else { return None };
    let simple = |e| matches!(expr(e), Expr::Ident(_)) && matches!(c.expr_res.get(&e), Some(ExprRes::Local(_)));
    match *expr(arg.value) {
        Expr::Int(_) => Some(field),
        Expr::Field { base, .. } if simple(base)
            && matches!(c.expr_res.get(&arg.value), Some(ExprRes::SliceLen)) => Some(field),
        _ if simple(arg.value) && is_scalar_ty(c, c.ty_of(arg.value)) => Some(field),
        _ => None,
    }
}

pub(super) fn pushed_field(c: &Checked, eid: u32, param: usize) -> u64 {
    let Some(field) = pushed_vector(c, eid, param, false) else { return 0 };
    if let Some(ExprRes::FieldAccess(_, i)) = c.expr_res.get(&field) { 1 << i } else { 0 }
}

// Only one pointer can reach the table. Its scalar vectors have independent storage.
fn nested_push(
    c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, expr: ExprId, key: u64, d: Dep,
) -> bool {
    if st.saturated || st.trust != 0 || !d.physical() || d.generation != 0 || d.target != key
        || !d.address || d.conditional { return false; }
    let Some(v) = pushed_vector(c, op.origin_expr, 0, true) else { return false };
    let Expr::Field { base: link, .. } = *c.program.arena.get_expr(v).0 else { return false };
    let Expr::Field { base: root, .. } = *c.program.arena.get_expr(link).0 else { return false };
    let Some(&ExprRes::FieldAccess(record, i)) = c.expr_res.get(&link) else { return false };
    let Some(&ExprRes::FieldAccess(table, j)) = c.expr_res.get(&v) else { return false };
    if i >= 31 || c.ty_of(root) != c.ty_of(expr) { return false; }
    for (k, f) in c.types.structs[record.0 as usize].fields.iter().enumerate() {
        if k != i && !is_scalar_ty(c, f.ty) { return false; }
    }
    for f in &c.types.structs[table.0 as usize].fields {
        if is_scalar_ty(c, f.ty) { continue; }
        if !c.vec_buf_elem(f.ty).is_some_and(|(_, ptr, elem)| !ptr && is_scalar_ty(c, elem)) { return false; }
    }
    // Taking the address of an element does not expose the parameter slot.
    let slot = (key & 0x00ff_ffff) as usize;
    if !matches!(c.program.arena.get_expr(expr).0, Expr::Ident(_)) || slot == 0
        || cfg.function(c).is_none_or(|f| slot > f.params.len()) || !storage::stable_parameter(cfg, key)
        || st.deps.iter().any(|loan| root_only(loan.place) == key) { return false; }
    let owner = compose_field(key, i as u64);
    let saved = assign::field_pointer::copied_field_pointers(c, cfg, st, owner, c.ty_of(link), true);
    st.inval_preserving(compose_field(owner, j as u64), key, u64::MAX, op.span, false, &saved);
    true
}

// The argument copy can carry only retained string fields. The helper
// still writes the incoming record, even when that copy has no root edge.
pub(super) fn retained_write(
    c: &Checked, cfg: &Scfg, st: &mut State, src: u32, expression: ExprId, fields: u64, op: ScfgOp,
) -> bool {
    let span = op.span;
    let key = expr_key(c, cfg, expression, 0);
    if root_kind(key) != SC_ROOT_PARAM || root_only(key) != key { return false; }
    let slot = place_key(cfg, src);
    if fields == 1 << 63 {
        let first = {
            let mut deps = st.source_deps(slot).copied();
            deps.next().filter(|_| deps.next().is_none())
        };
        if first.is_some_and(|d| nested_push(c, cfg, st, op, expression, key, d)) { return true; }
    }
    let mut seen = false;
    for &d in st.source_deps(slot).filter(|d| d.physical()) {
        if !retained_param(c, cfg, slot, key, expression.0, d) { return false; }
        seen = true;
    }
    if !seen || !copy::incoming_parameter(c, cfg, st, expression, key) { return false; }
    if fields == 0 || fields & (1 << 63) != 0 {
        st.inval_except(key, key, span, false);
    } else {
        for i in 0..63 {
            if fields & (1 << i) != 0 { st.inval_except(compose_field(key, i), key, span, false); }
        }
    }
    true
}

pub(super) fn precise(c: &Checked, cfg: &Scfg, st: &State, src: u32, expression: ExprId) -> bool {
    let key = place_key(cfg, src);
    if key == u64::MAX || !matches!(c.types.get(c.ty_of(expression)), Ty::Ptr { .. }) { return false; }
    let actual = expr_key(c, cfg, expression, 0);
    let mut seen = false;
    for d in st.source_deps(key).filter(|d| d.physical()) {
        seen = true;
        if d.generation != 0 || d.target & (1 << 52) != 0 { return false; }
        if d.address { continue; }
        let parameter = d.kind == 0 && d.target == actual && root_only(actual) == actual
            && root_kind(actual) == SC_ROOT_PARAM
            && matches!(c.program.arena.get_expr(expression).0, Expr::Ident(_));
        // A default parameter dependency names its initial pointer value.
        let assigned = parameter && cfg.ops.iter().any(|op| {
            matches!(op.kind, SC_ASSIGN | SC_COPY | SC_MOVE | SC_BORROW)
                && cfg.places.get(op.dst as usize).is_some_and(|p| p.projection_len == 0)
                && place_key(cfg, op.dst) == actual
        });
        if !parameter || assigned { return false; }
    }
    seen
}

// Literal fields also contribute to the whole record. A call result can
// carry unprojected backing even when a sibling later copies the same loan.
pub(super) fn sibling_backing(cfg: &Scfg, st: &State, field: u64, moved: Option<&Checked>) -> bool {
    let root = root_only(field);
    if root_kind(root) != SC_ROOT_LOCAL || field & (1 << 52) != 0 { return false; }
    let mut found = false;
    for &d in &st.deps {
        if root_only(d.place) != root { continue; }
        if d.place != root {
            if overlap(d.place, field) { return false; }
            continue;
        }
        if d.generation != 0 || d.conditional || !st.deps.iter().any(|p| p.place != root && root_only(p.place) == root
            && *p == Dep { place: p.place, ..d }) { return false; }
        found = true;
    }
    if !found { return false; }
    let mut writes = cfg.ops.iter().enumerate().filter(|(_, op)| place_key(cfg, op.dst) == root);
    let Some((i, bind)) = writes.next() else { return false };
    if i == 0 || writes.next().is_some() { return false; }
    let value = cfg.ops[i - 1];
    if value.kind != SC_ASSIGN || value.dst != bind.src || value.src != SC_NO { return false; }
    if let Some(c) = moved {
        bind.kind == SC_MOVE && value.origin_expr == bind.origin_expr
            && matches!(c.program.arena.exprs.get(value.origin_expr as usize),
                Some((Expr::StructLit { fields, .. }, _)) if !fields.is_empty())
    } else {
        bind.kind == SC_ASSIGN && value.target != 0
    }
}

pub(super) fn returned(cfg: &Scfg, st: &mut State, dst: u64, src: u32, fields: u64, kind: u8, span: ScfgSpan) {
    let key = place_key(cfg, src);
    let deps: Vec<_> = st.source_deps(key).copied().filter(|d| d.physical()).collect();
    for i in 0..63 {
        if fields & (1 << i) == 0 { continue; }
        if deps.is_empty() && root_kind(key) != SC_ROOT_TEMP {
            let _ = add_dep(st, Dep { place: dst, target: compose_field(key, i), origin: span, kind, ..Dep::default() });
        }
        for d in &deps {
            let field = compose_field(d.target, i);
            if d.address && kind == 0 && !sibling_backing(cfg, st, field, None) {
                projection::copy_elements(st, dst, field, false);
            }
            let _ = add_dep(st, Dep { place: dst, target: field, origin: span, kind, address: false, ..*d });
        }
    }
}

pub(super) fn mutated(cfg: &Scfg, st: &mut State, src: u32, fields: u64, span: ScfgSpan, shared: bool, active: u64) {
    let key = place_key(cfg, src);
    let deps: Vec<_> = st.source_deps(key).copied().filter(|d| d.physical()).collect();
    expire_projected_aliases(st, &deps, key, active, span, shared);
    for i in 0..63 {
        if fields & (1 << i) == 0 { continue; }
        if root_kind(key) != SC_ROOT_TEMP { st.inval(compose_field(key, i), span, false); }
        for d in &deps { st.inval_except(compose_field(d.target, i), key, span, false); }
    }
}

pub(super) fn mutate_inline(st: &mut State, key: u64, paths: &[u64], span: ScfgSpan, shared: bool, active: u64) -> bool {
    use super::super::super::summary::field_writes::project_write;
    if paths.is_empty() || st.saturated { return false; }
    let mut deps = Vec::new();
    for d in st.source_deps(key).copied().filter(|d| d.physical()) {
        // Indexed storage has no complete field key.
        if d.storage.is_some() { return false; }
        deps.push(d);
    }
    let local = root_kind(key) != SC_ROOT_TEMP;
    let bases = deps.iter().map(|d| d.target).chain(local.then_some(key));
    // Reject the entire refinement if a caller-side projection cannot be represented.
    if bases.clone().any(|base| paths.iter().any(|&p| project_write(base, p) & (1 << 52) != 0)) { return false; }
    expire_projected_aliases(st, &deps, key, active, span, shared);
    for &p in paths {
        if local { st.inval(project_write(key, p), span, false); }
        for d in &deps { st.inval_except(project_write(d.target, p), key, span, false); }
    }
    true
}

fn expire_projected_aliases(st: &mut State, deps: &[Dep], key: u64, active: u64, span: ScfgSpan, shared: bool) {
    // A projected address can compete with aliases of the same field.
    // A root pointer still identifies its record after a field write.
    for d in deps.iter().filter(|d| !shared && d.address && field_tag(d.target) != 0) {
        let mut hit = false;
        for alias in &mut st.deps {
            if alias.place != key && alias.place != active && alias.place != root_only(active)
                && alias.target == d.target && alias.address && alias.physical() {
                alias.invalidate(st.current_op);
                hit = true;
            }
        }
        if hit { let _ = add_event(&mut st.inval, root_only(d.target), span); }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::tests::findings;

    #[test]
    fn aggregate_returns_preserve_the_selected_parameter_field() {
        let declarations = concat!(
            "struct Buffer: data uint[2]\nBuffer.change(): data=[3,4]\n",
            "Buffer.view() const []uint: data[:]\nstruct Pair: left,right Buffer\n",
            "struct Owner: n uint\nOwner.close(): _=n\n",
            "struct Result: text const []uint,owned Owner\n",
            "take(p const *Pair) Result: Result{p.left.view(),Owner{1}}\n",
            "relay(p const *Pair) Result: take(p)\n");
        for getter in ["take", "relay"] {
            for (field, invalid) in [("left", true), ("right", false)] {
                let source = format!("{declarations}f(p *Pair) uint {{ r={getter}(p); p.{field}.change(); r.text.len }}\n");
                let out = findings(&source);
                assert_eq!(out.iter().any(|d| d.kind == DIAG_VIEW_MUT), invalid, "{source}\n{out:?}");
            }
        }
        let pointer_fields = declarations.replace("left,right Buffer", "left,right *Buffer");
        let source = format!("{pointer_fields}f(p *Pair) uint {{ r=take(p); p.right.change(); r.text.len }}\n");
        assert!(findings(&source).iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}");
        let borrowed_fields = concat!(
            "struct Pair: left []uint,right []uint\nstruct Owner: n uint\nOwner.close(): _=n\n",
            "struct Result: text []uint,owned Owner\n",
            "take(p *Pair) Result: Result{p.left,Owner{1}}\n",
            "f(p *Pair) uint { r=take(p); p.right[0]=2; r.text.len }\n");
        assert!(findings(borrowed_fields).iter().any(|d| d.kind == DIAG_VIEW_MUT));
    }

    #[test]
    fn projected_argument_mutation_keeps_the_active_pointer_and_invalidates_competing_aliases() {
        let decl = concat!(
            "struct Buffer: len uint,data uint[2]\nBuffer.push(x uint): data=[x,x]\n",
            "struct Item: bytes,ids Buffer\nstruct Pack: l,r Item\nItem.close(): ids.len=0\n",
            "mutate(i *Item): i.ids.push(3)\nf(top *Pack,b bool):\n");
        for (binding, read, stale) in [
            ("y=if b: &top.l else: &top.r", "y.ids.len", true),
            ("if b { y=&top.l }", "y.ids.len", true),
            ("y=&top.l", "y.ids.len", true),
            ("y=x", "y.ids.len", true),
            ("y=&top.r", "y.ids.len", false),
            ("y=&top.r", "y.bytes.len", false),
            ("y=if b: &top.l else: &top.r", "x.ids.len", false),
            ("y=&top.l", "x.ids.len", false),
        ] {
            let source = format!("{decl} x=&top.l; y=&top.r; {binding}; mutate(x); _={read}\n");
            let ds = findings(&source);
            assert_eq!(ds.iter().any(|d| d.kind == DIAG_VIEW_MUT), stale, "{source}\n{ds:?}");
            if binding.starts_with("y=if") && stale {
                let d = ds.iter().find(|d| d.kind == DIAG_VIEW_MUT).unwrap();
                assert_eq!((d.primary.col, d.origin.col, d.invalidation.col), (64, 30, 51));
            }
        }
    }

    #[test]
    fn descendant_writes_keep_root_pointer_identity_and_disjoint_projected_fields() {
        let decl = concat!("struct Item: first,second uint[2]\nstruct Pack: l,r Item\n",
            "struct Outer: a,b Pack\nstruct Handle: p *Item\nmutate(i *Item): i.first=[3,4]\n");
        for (params, body) in [
            ("p *Item", "q=p; mutate(p); q.first[0]"),
            ("", "a Item; p=&a; q=p; mutate(p); q.first[0]"),
            ("p *Pack", "v=p.l.second[:]; mutate(&p.l); v[0]"),
            ("p *Pack", "v=p.r.first[:]; mutate(&p.l); v[0]"),
            ("p *Pack", "v=&p.l.second; mutate(&p.l); (*v)[0]"),
            ("p *Outer", "v=&p.a.r; mutate(&p.a.l); v.first[0]"),
            ("p *Outer", "v=&p.b.l; mutate(&p.a.l); v.first[0]"),
            ("p *Pack", "h=Handle{&p.l}; mutate(h.p); h.p.first[0]"),
        ] {
            let source = format!("{decl}f({params}) uint {{ {body} }}\n");
            let ds = findings(&source);
            assert!(ds.is_empty(), "{source}\n{ds:?}");
        }
        for (ty, body) in [
            ("Pack", "v=p.l.first[:]; mutate(&p.l); v[0]"),
            ("Pack", "v=&p.l.first; mutate(&p.l); (*v)[0]"),
            ("Outer", "v=&p.a.l; mutate(&p.a.l); v.first[0]"),
        ] {
            let source = format!("{decl}f(p *{ty}) uint {{ {body} }}\n");
            let ds = findings(&source);
            assert!(ds.iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}\n{ds:?}");
        }
    }

    #[test]
    fn first_parameter_field_effects_keep_siblings_and_alias_returns() {
        let decl = "struct Part: data uint[2]\nPart.overwrite(): data=[3,4]\nPart.view() []uint: data[:]\nstruct Pair: left,right Part\nwrite(p *Pair): p.left.overwrite()\nrelay(p *Pair): write(p)\nget(p *Pair) *Part: &p.right\nalias(p *Pair) *Part { q=&p.right; q }\n";
        for call in ["write(&p)", "relay(&p)"] {
            for field in ["left", "right"] {
                let source = format!("{decl}f() uint {{ p Pair; v=p.{field}.view(); {call}; v[0] }}\n");
                let ds = findings(&source);
                assert_eq!(ds.iter().any(|d| d.kind == DIAG_VIEW_MUT), field == "left", "{source}\n{ds:?}");
            }
        }
        for helper in ["get", "alias"] {
            let source = format!("{decl}f() uint {{ p Pair; q={helper}(&p); v=q.view(); p.left.overwrite(); v[0] }}\n");
            assert!(findings(&source).is_empty(), "{source}");
            let source = format!("{decl}f() uint {{ p Pair; q={helper}(&p); v=q.view(); p.right.overwrite(); v[0] }}\n");
            assert!(findings(&source).iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}");
        }
    }

    #[test]
    fn closing_pointer_arguments_keeps_non_owning_referents_live() {
        let decl = "struct Part: n uint\nPart.close(): n=0\nstruct Pair: borrowed *Part,owned Part\nPair.close(): owned.close()\nfinish(p *Pair): p.close()\n";
        let source = format!("{decl}f() uint {{ a=Part{{1}}; p=Pair{{&a Part{{2}}}}; finish(&p); a.n }}\n");
        assert!(findings(&source).is_empty(), "{source}");
        let source = format!("{decl}f() uint {{ a=Part{{1}}; p=Pair{{&a Part{{2}}}}; finish(&p); p.owned.n }}\n");
        assert!(!findings(&source).is_empty(), "{source}");
    }

    #[test]
    fn indexed_parameter_effects_fall_back_before_composing_relative_fields() {
        let decl = concat!(
            "struct Part: data uint[2]\nPart.view() []uint: data[:]\n",
            "struct Pair: left,right Part\nget(p *Pair) *Part: &p.right\n",
            "write(p *Part): p.data=[3,4]\n");
        for (binding, argument, target) in [
            ("a=Pair{}", "&a", "&a.right"),
            ("a=[Pair{}]", "&a[0]", "&a[0].right"),
        ] {
            let source = format!("{decl}f() uint {{ {binding}; q=get({argument}); v=q.view(); write({target}); v[0] }}\n");
            let out = findings(&source);
            assert!(out.iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}\n{out:?}");
        }
        for (ret, body) in [
            ("*Part", "a=[Pair{}]; get(&a[0])"),
            ("[]uint", "a=[Pair{}]; q=get(&a[0]); q.view()"),
        ] {
            let source = format!("{decl}f() {ret} {{ {body} }}\n");
            assert!(findings(&source).iter().any(|d| d.kind == DIAG_ESCAPE), "{source}");
        }
    }

    #[test]
    fn plain_external_pointer_parameters_keep_sibling_precision() {
        let decl = concat!(
            "struct Part: data uint[2]\nPart.view() []uint: data[:]\n",
            "struct Pair: left,right Part\nwrite(p *Pair): p.left.data=[3,4]\n",
            "get(p *Pair) *Part: &p.right\n");
        for (field, mutates) in [("left", true), ("right", false)] {
            let source = format!("{decl}f(p *Pair) uint {{ v=p.{field}.view(); write(p); v[0] }}\n");
            let out = findings(&source);
            assert_eq!(out.iter().any(|d| d.kind == DIAG_VIEW_MUT), mutates, "{source}\n{out:?}");
        }
        let source = format!("{decl}f(p *Pair) uint {{ q=get(p); v=q.view(); write(p); v[0] }}\n");
        let out = findings(&source);
        assert!(out.is_empty(), "{source}\n{out:?}");
    }
}
