//! The caller receives the result only after all postconditions succeed.
use super::*;
use crate::ast::visit::Visit;

// The thunk resolves captures by slot, including through a nested closure.
struct PostCaptures<'a, 'b, 't> {
    ck: &'b Checker<'t>,
    arena: &'a Arena,
    sc: &'b mut SCtx,
    slots: &'b [Option<VarId>],
    locals: Vec<&'a str>,
}

impl<'a> Visit<'a> for PostCaptures<'a, '_, '_> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}
    fn expr(&mut self, id: ExprId) {
        if self.ck.folded_field(id) { return; }
        let e = self.arena.get_expr(id).0;
        self.ck.post_read(self.arena, id, self.sc, 0, Some(self.slots));
        if !matches!(e, Expr::Lambda { .. }) { self.children(e); }
    }
}

impl Checker<'_> {
    // The ordinary body owns its parameters even when contracts are omitted.
    // A precondition can replace an owner before the body moves it.
    pub(in super::super) fn consumes_parameter(&mut self, sc: &mut SCtx, v: VarId, replace: bool) -> bool {
        let Some((id, span, post)) = sc.auto.contract else { return false };
        if replace && !post || !sc.params.contains_key(&v) || !sc.auto.ids.contains_key(&v) { return false; }
        self.emit_e123(sc, id, span, "a contract cannot move or close an owning parameter".into());
        true
    }

    // A dynamic read selects one element and still has a field suffix. Writes can close the whole array.
    fn post_segments(&self, arena: &Arena, mut id: ExprId, getter: bool) -> (ExprId, Vec<String>) {
        let mut parts = Vec::new();
        loop {
            if getter && self.direct_self_slot(arena, id).is_some() { break; }
            if matches!(self.expr_res.get(&id), Some(ExprRes::WithField(..) | ExprRes::Global(..))) { break; }
            match *arena.get_expr(id).0 {
                Expr::Field { base, ref name } if !getter
                    || matches!(self.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) => {
                    parts.push(format!(".{name}"));
                    id = base;
                }
                Expr::Index { base, idx, .. } => {
                    if getter && !self.is_ty(base, |t| matches!(t, Ty::Array { .. })) { break; }
                    let ty = self.expr_ty[idx.0 as usize];
                    match (arena.get_expr(idx).0, self.expr_res.get(&idx)) {
                        (Expr::Int(k), _) | (_, Some(ExprRes::Const(k)))
                            if ty != NO_TY && self.integer_max(ty).is_some_and(|max| *k <= max) =>
                            parts.push(format!("[{k}]")),
                        _ if getter => break,
                        _ => parts.push("[]".into()),
                    }
                    id = base;
                }
                Expr::Deref(inner) | Expr::AddrOf(inner) if !getter => id = inner,
                Expr::Cast { inner, .. } if !getter && self.expr_ty[id.0 as usize] == self.expr_ty[inner.0 as usize] =>
                    id = inner,
                _ => break,
            }
        }
        (id, parts)
    }

    // A simple scalar getter can only read the named field of a pointer-free receiver.
    fn post_getter(&self, arena: &Arena, recv: ExprId, f: FnId) -> Option<String> {
        let sig = &self.fns[f.0 as usize];
        if !sig.params.is_empty() || sig.fallible || !sig.errs.is_empty() { return None; }
        let mut ty = self.expr_ty[recv.0 as usize];
        if ty == NO_TY { return None; }
        if let Ty::Ptr { inner, .. } = *self.types.get(ty) { ty = inner; }
        let Ty::Struct(sid) = *self.types.get(ty) else { return None };
        if sig.recv != Some(sid) || safety_util::is_escape_ty(&self.types, ty, &mut Vec::new()) { return None; }
        let ret = self.getter_result(arena, f)?;
        if !self.number(ret) { return None; }
        let (root, parts) = self.post_segments(arena, ret, true);
        let slot = self.direct_self_slot(arena, root)?;
        let (ExprRes::SelfField(owner, _) | ExprRes::FieldAccess(owner, _)) = self.expr_res.get(&root)? else {
            return None;
        };
        if *owner != sid { return None; }
        let field = self.types.structs[sid.0 as usize].fields.get(slot)?;
        Some(Self::join_segs(parts, Some(&field.name)))
    }

    // Resolve the parameter now, before a local in the body can shadow its name.
    pub(super) fn record_post_read(&self, arena: &Arena, id: ExprId, sc: &mut SCtx, proj: u8) {
        self.post_read(arena, id, sc, proj, None);
    }

    fn post_read(&self, arena: &Arena, id: ExprId, sc: &mut SCtx, proj: u8, outer: Option<&[Option<VarId>]>) {
        let (place, site) = match arena.get_expr(id).0 {
            Expr::Lambda { body, .. } => {
                let Some(ExprRes::Closure { captures, .. }) = self.expr_res.get(&id) else { return };
                let slots: Vec<_> = captures.iter().map(|(name, from, recv)| match (outer, *from, *recv) {
                    (None, None, false) => sc.lookup(name).filter(|v| sc.params.contains_key(v) && sc.auto.ids.contains_key(v)),
                    (Some(parent), Some(i), _) => parent.get(i).copied().flatten(),
                    _ => None,
                }).collect();
                if slots.iter().any(Option::is_some) {
                    PostCaptures { ck: self, arena, sc, slots: &slots, locals: Vec::new() }.block(body);
                }
                return;
            }
            Expr::Slice { base, .. } => (*base, *base),
            Expr::AddrOf(base) => (*base, id),
            _ if proj != 0 || self.folded_field(id) => return,
            Expr::Field { base, .. } if matches!(self.expr_res.get(&id),
                Some(ExprRes::MethodCall { .. } | ExprRes::IfaceCall { .. })) => (*base, *base),
            Expr::Ident(_) | Expr::Field { .. } | Expr::Index { .. } | Expr::Deref(_) => (id, id),
            _ => return,
        };
        // The same projection can visit its base again through a dereference or an address.
        if let Some(&(_, _, mut outer)) = sc.auto.post_reads.last() {
            if outer == id { return; }
            while let Expr::Index { base, .. } | Expr::Field { base, .. } | Expr::AddrOf(base)
                | Expr::Deref(base) | Expr::Cast { inner: base, .. } = *arena.get_expr(outer).0 {
                if base == id { return; }
                outer = base;
            }
        }
        let (root, parts) = self.post_segments(arena, place, false);
        let resolved = if let Some(slots) = outer {
            let Some(ExprRes::Capture(i, _)) = self.expr_res.get(&root) else { return };
            let Some(&Some(v)) = slots.get(*i) else { return };
            Some((v, String::new()))
        } else { self.extract_var_path(arena, root, sc) };
        let Some((v, mut path)) = resolved else { return };
        if !sc.params.contains_key(&v) || !sc.auto.ids.contains_key(&v) { return; }
        // A with binding can already stand for every element of its source array.
        if matches!(self.expr_res.get(&root), Some(ExprRes::WithField(k, ..)) if sc.with_roots.contains_key(k)) {
            let Some((_, bound)) = self.extract_var_path(arena, place, sc) else { return };
            path = bound;
        } else {
            path.push_str(&Self::join_segs(parts, None));
            if let Some(&ExprRes::MethodCall { func, .. }) = self.expr_res.get(&id)
                && let Some(suffix) = self.post_getter(arena, place, func) {
                path.push_str(&suffix);
            }
        }
        sc.auto.post_reads.push((v, path, site));
    }

    pub(in super::super) fn check_post_reads(&mut self, arena: &Arena, sc: &mut SCtx, st: &State) {
        if sc.auto.post_reads.is_empty() || st.diverged || sc.defer_base != 0 || sc.auto.contract.is_some() { return; }
        let reads = std::mem::take(&mut sc.auto.post_reads);
        for &(v, ref path, id) in &reads {
            if !st.moved.contains(&v) && !st.closed.contains(&v)
                && !st.closed_paths.keys().any(|(owner, p)| *owner == v && post_overlap(path, p)) { continue; }
            let message = "postcondition reads an owning parameter after it was moved or closed";
            self.emit_e123(sc, id, arena.get_expr(id).1, message.into());
        }
        sc.auto.post_reads = reads;
    }

    pub(in super::super) fn contract_drops(
        &mut self, arena: &Arena, bi: usize, sum: &SafetySummaries, sc: &mut SCtx, st: &State,
    ) {
        let (fid, _, reqs, ens, _) = &self.fn_bodies[bi];
        if reqs.is_empty() && ens.is_empty() { return; }
        let (fid, reqs, ens) = (*fid, reqs.clone(), ens.clone());

        // Nested contract blocks must not consume the function body's cleanup plan.
        sc.cleanups.push(std::mem::take(&mut sc.auto.bindings));
        if !reqs.is_empty() {
            let mut pre = st.clone();
            for id in reqs {
                sc.auto.contract = Some((id, arena.get_expr(id).1, false));
                self.safety_expr(arena, id, sum, sc, &mut pre, Dest::Read);
                if pre.diverged { break; }
            }
        }
        let params = sc.cleanups.pop().unwrap();

        if let Some(&first) = ens.first() {
            let mut post = st.clone();
            let ty = self.fns[fid.0 as usize].ret;
            sc.scopes.push(FxMap::default());
            let ret = (ty != self.types.void && ty != NO_TY).then(|| {
                let v = sc.def_var((0, u32::MAX), "ret");
                sc.set_var_ty(v, ty);
                post.bind(v, false, false, Default::default());
                self.track_local(sc, &mut post, sum, Binding::Post(fid), v, ty, arena.get_expr(first).1, true);
                v
            });
            sc.cleanups.push(std::mem::take(&mut sc.auto.bindings));
            for id in ens {
                let span = arena.get_expr(id).1;
                sc.auto.contract = Some((id, span, true));
                if let Some(&idx) = ret.and_then(|v| sc.auto.ids.get(&v)) {
                    self.drops.implicit.owners[idx].span = span;
                }
                self.safety_expr(arena, id, sum, sc, &mut post, Dest::Read);
                if post.diverged { break; }
                if let Some(v) = ret && (post.live.get(&v).is_some_and(|&bits| bits != LIVE)
                    || post.moved.contains(&v) || post.closed.contains(&v) || self.partial_drop(&post, v, "", ty)) {
                    let message = "a successful postcondition must leave 'ret' live";
                    self.emit_e123(sc, id, span, message.into());
                    break;
                }
            }
            sc.cleanups.pop();
            sc.scopes.pop();
        }
        sc.auto.contract = None;
        sc.auto.bindings = params;
    }

    pub(in super::super) fn check_exit(&mut self, arena: &Arena, sum: &SafetySummaries, sc: &mut SCtx, st: &State) {
        if sc.cleanups.iter().any(|scope| !scope.is_empty()) {
            let mut fail = st.clone();
            self.function_exit(arena, None, Dest::Move, sum, sc, &mut fail);
        }
    }

    pub(in super::super) fn function_exit(
        &mut self, arena: &Arena, value: Option<ExprId>, dest: Dest,
        sum: &SafetySummaries, sc: &mut SCtx, st: &mut State,
    ) {
        // An operand can break or continue a loop inside an index. In that case, keep
        // the base protected until the operand completes and the exit is certain.
        let indexed = !sc.index_roots.is_empty();
        let delay = indexed && sc.loops.last().is_some_and(|l| l.in_index);
        let mut active = (indexed && !delay).then(|| std::mem::take(&mut sc.index_roots));
        let snap = value.and_then(|v| {
            // A failure transfers its payload without borrowing it as the success type.
            self.safety_expr(arena, v, sum, sc, st, dest);
            if dest == Dest::Return { self.capture_ret_snap(arena, v, sum, sc, st) } else { None }
        });
        if dest == Dest::Return { self.check_post_reads(arena, sc, st); }
        if delay { active = Some(std::mem::take(&mut sc.index_roots)); }
        self.run_cleanups_checking_ret(arena, 0, snap.as_ref(), sum, sc, st);
        if let Some(roots) = active { sc.index_roots = roots; }
    }
}

// Each [] in a read matches one concrete index in a closed path.
fn post_overlap(mut read: &str, mut closed: &str) -> bool {
    use crate::check::safety_state::paths_overlap;

    while let Some((prefix, rest)) = read.split_once("[]") {
        if closed.len() <= prefix.len() { return paths_overlap(prefix, closed); }
        let Some(index) = closed.strip_prefix(prefix).and_then(|p| p.strip_prefix('[')) else { return false };
        let Some((_, tail)) = index.split_once(']') else { return false };
        read = rest;
        closed = tail;
    }
    paths_overlap(read, closed)
}
