//! Check proposed propagation together, without changing the settled signatures.
use super::*;
use crate::span::FileId;

type Site = (FileId, u32);
type Arrival<'a> = (Site, FnId, &'a str, Option<TyId>);
type Blocked<'a> = FxMap<Site, Refusal<'a>>;
type Edges<'a> = FxMap<FnId, Vec<(FnId, Vec<&'a str>)>>;

#[derive(Clone, Copy)]
enum Refusal<'a> {
    Specialization,
    Caller,
    Pending,
    Conflict(&'a str, Option<TyId>, Option<TyId>),
}

struct Callers<'a, 'b> {
    arena: &'a Arena,
    checker: &'a Checker<'b>,
    caller: FnId,
    edges: Edges<'a>,
    names: Vec<&'a str>,
    pending: Vec<ExprId>,
}

impl<'a> Visit<'a> for Callers<'a, '_> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.names }
    fn assign(&mut self, _: &'a str) {}
    fn bind_typed(&mut self, _: &'a str, _: Option<&'a TypeExpr>) {}
    fn expr(&mut self, id: ExprId) { self.pending.push(id); }
}

impl<'a> Callers<'a, '_> {
    fn link(&mut self, mut id: ExprId) -> bool {
        let mut handled = Vec::new();
        while let Some((Expr::Catch { inner, arms, .. }, _)) = self.arena.exprs.get(id.0 as usize) {
            if *inner == id { return false; }
            for arm in arms {
                if arm.tags.is_empty() { return false; }
                handled.extend(arm.tags.iter().map(String::as_str));
            }
            id = *inner;
        }
        let Some((Expr::Call { callee, args, .. }, _)) = self.arena.exprs.get(id.0 as usize) else { return false };
        let c = self.checker;
        let target = match c.expr_res.get(callee) {
            Some(ExprRes::Fn(f) | ExprRes::FnVal(f) | ExprRes::MethodCall { func: f, .. }
                | ExprRes::Closure { thunk: f, .. }) => Some(*f),
            _ => c.known_fn(*callee, args.len()).or_else(|| c.closure_target(*callee)),
        };
        if let Some(f) = target && c.fns.get(f.0 as usize).is_some_and(|f| f.errs_explicit.is_none()) {
            self.edges.entry(f).or_default().push((self.caller, handled));
            return true;
        }
        false
    }

    fn matches(&self, mi: usize, recv: Option<&str>, callee: ExprId, owner: usize, other: &FnDecl) -> bool {
        let c = self.checker;
        let name = &other.name;
        if let Expr::Field { base, .. } = self.arena.get_expr(callee).0 {
            let Expr::Ident(q) = self.arena.get_expr(*base).0 else { return other.recv.is_some() };
            if q == "self" { return mi == owner && other.recv.as_deref() == recv; }
            return match c.lookup_member_mod(mi, q, name) {
                Some(m) => m == owner && other.recv.is_none(),
                None => other.recv.is_some(),
            };
        }
        if other.recv.is_some() { return mi == owner && other.recv.as_deref() == recv; }
        if c.has_callable(mi, name) { return mi == owner; }
        c.find_imported_mod_ro(mi, name, Checker::has_callable).ok().flatten() == Some(owner)
    }

    // With frontend errors the cutover checker can leave a generic close
    // uninstantiated. Follow names in those templates only to withhold edits,
    // never to claim a specific conflict that has not been checked.
    fn pending_closes(&mut self) -> FxSet<Site> {
        let c = self.checker;
        let mut seen = FxSet::default();
        let mut todo = Vec::new();
        for (i, ty) in c.types.tys.iter().enumerate() {
            let origin = match ty {
                Ty::Struct(s) => &c.types.structs[s.0 as usize].generic_origin,
                Ty::Enum(e) => &c.types.enums[e.0 as usize].generic_origin,
                _ => continue,
            };
            let Some((mi, name, _)) = origin else { continue };
            if let Some(f) = c.generic_methods.get(&(*mi, name.clone(), "close".into()))
                && f.params.is_empty() && f.type_params.is_empty() && c.known_close_fn(TyId(i as u32)).is_none()
            { todo.push((*mi, f)); }
        }
        if todo.is_empty() { return seen; }
        let mut by_name: FxMap<&str, Vec<_>> = FxMap::default();
        for (mi, m) in c.generic_fns.iter().enumerate() {
            for f in m.values() { by_name.entry(&f.name).or_default().push((mi, f)); }
        }
        for ((mi, ..), f) in &c.generic_methods {
            by_name.entry(&f.name).or_default().push((*mi, f));
        }
        while let Some((mi, f)) = todo.pop() {
            if !seen.insert((f.span.file, f.span.start)) { continue; }
            self.pending.extend(f.params.iter().filter_map(|p| p.default));
            self.list(&f.reqs);
            self.list(&f.ens);
            self.block(&f.body);
            while let Some(id) = self.pending.pop() {
                let expr = self.arena.get_expr(id).0;
                if let Expr::Call { callee, .. } | Expr::GenericRef { base: callee, .. } = expr
                    && let Expr::Ident(n) | Expr::Field { name: n, .. } = self.arena.get_expr(*callee).0
                    && let Some(decls) = by_name.get(n.as_str())
                {
                    for &(owner, other) in decls {
                        if !seen.contains(&(other.span.file, other.span.start))
                            && self.matches(mi, f.recv.as_deref(), *callee, owner, other)
                        { todo.push((owner, other)); }
                    }
                }
                self.children(expr);
            }
        }
        seen
    }

    fn collect(&mut self, bodies: &'a [FnBody]) {
        for (fid, _, reqs, ens, body) in bodies {
            self.caller = *fid;
            self.list(reqs);
            self.list(ens);
            self.block(body);
            while let Some(id) = self.pending.pop() {
                let Some((expr, _)) = self.arena.exprs.get(id.0 as usize) else { continue };
                match expr {
                    Expr::Lambda { .. } => continue, // Has a separate function body.
                    Expr::Try(inner) => { self.link(*inner); }
                    Expr::Catch { propagate: true, .. } => { self.link(id); }
                    _ => {}
                }
                self.children(expr);
            }
        }
    }
}

// Keep both witnesses so all contributors, even duplicates, get a useful reason.
fn conflicts<'a>(arrivals: &[Arrival<'a>], blocked: &mut Blocked<'a>) {
    let mut pairs = FxMap::default();
    for &(site, fid, tag, ty) in arrivals {
        if blocked.contains_key(&site) { continue; }
        let (first, other) = pairs.entry((fid, tag)).or_insert((ty, None));
        if *first != ty { other.get_or_insert(ty); }
    }
    for &(site, fid, tag, ty) in arrivals {
        let Some(&(first, Some(other))) = pairs.get(&(fid, tag)) else { continue };
        blocked.entry(site).or_insert(Refusal::Conflict(tag, ty, if ty == first { other } else { first }));
    }
}

impl Checker<'_> {
    // One visit per function for each proposed member, including cycles and diamonds.
    fn trace_edits<'a>(&self, seeds: &[Arrival<'a>], edges: &Edges<'_>, blocked: &mut Blocked<'a>) {
        if edges.is_empty() { return; }
        let mut seen = vec![0; self.fns.len()];
        let mut work = Vec::new();
        let mut arrivals = Vec::new();
        for (i, &(site, origin, tag, ty)) in seeds.iter().enumerate() {
            if blocked.contains_key(&site) { continue; }
            work.clear();
            work.push(origin);
            while let Some(fid) = work.pop() {
                let Some(mark) = seen.get_mut(fid.0 as usize) else { continue };
                if *mark == i + 1 { continue; }
                *mark = i + 1;
                let f = &self.fns[fid.0 as usize];
                let known = f.errs_explicit.as_ref().unwrap_or(&f.errs);
                if let Some((other, _)) = known.member(tag)
                    && other != ty && other != Some(self.types.error)
                {
                    blocked.insert(site, Refusal::Conflict(tag, ty, other));
                    break;
                }
                if f.errs_explicit.is_some() || self.erased.callback_error_types.contains_key(&fid) {
                    let mut one = ErrSet::new();
                    one.add(tag, ty, Span::default());
                    if self.propagation_refusal(fid, &one).is_some() {
                        blocked.insert(site, Refusal::Caller);
                        break;
                    }
                }
                if known.contains(tag) || f.errs_explicit.is_some() { continue; }
                arrivals.push((site, fid, tag, ty));
                if let Some(links) = edges.get(&fid) {
                    for (caller, handled) in links {
                        if !handled.contains(&tag) { work.push(*caller); }
                    }
                }
            }
        }
        conflicts(&arrivals, blocked);
    }

    pub(in super::super) fn finish_try_edits(&mut self, ctx: &mut FnCtx, arena: &Arena, cutover: bool) {
        if ctx.try_edits.is_empty() { return; }
        let site = |span: Span| (span.file, span.end);
        let mut blocked = Blocked::default();
        for &(_, _, row) in &ctx.try_edits {
            if let Some(d) = self.diags.items.get(row) && d.fix.is_none() {
                blocked.insert(site(d.span), Refusal::Specialization);
            }
        }
        let mut seeds: Vec<Arrival<'_>> = Vec::new();
        for &(fid, id, row) in &ctx.try_edits {
            let Some(d) = self.diags.items.get(row) else { continue };
            let at = site(d.span);
            if blocked.contains_key(&at) { continue; }
            let Some(set) = self.expr_err.get(&id) else { continue };
            for tag in set.iter() {
                let ty = set.payload(tag);
                if ty != Some(self.types.error) { seeds.push((at, fid, tag, ty)); }
            }
        }
        conflicts(&seeds, &mut blocked);
        let mut callers = Callers {
            arena, checker: self, caller: FnId(0), edges: FxMap::default(),
            names: Vec::new(), pending: Vec::new(),
        };
        if seeds.iter().any(|&(at, fid, ..)| !blocked.contains_key(&at)
            && self.fns.get(fid.0 as usize).is_some_and(|f| f.errs_explicit.is_none()))
        {
            callers.collect(&self.fn_bodies);
            // An edit refused along an existing path must not forward other
            // candidates. Freeze the surviving edges for the second pass.
            self.trace_edits(&seeds, &callers.edges, &mut blocked);
            let mut proposed = false;
            for &(fid, id, row) in &ctx.try_edits {
                if let Some(d) = self.diags.items.get(row) && !blocked.contains_key(&site(d.span)) {
                    callers.caller = fid;
                    proposed |= callers.link(id);
                }
            }
            if proposed { self.trace_edits(&seeds, &callers.edges, &mut blocked); }
        }
        if cutover && !self.generic_methods.is_empty()
            && ctx.try_edits.iter().any(|&(fid, _, row)| self.fns[fid.0 as usize].is_mono
                && !blocked.contains_key(&site(self.diags.items[row].span)))
        {
            let pending = callers.pending_closes();
            for &(fid, _, row) in &ctx.try_edits {
                let f = &self.fns[fid.0 as usize];
                if f.is_mono && pending.contains(&(f.span.file, f.span.start)) {
                    blocked.entry(site(self.diags.items[row].span)).or_insert(Refusal::Pending);
                }
            }
        }
        for (_, id, row) in ctx.try_edits.drain(..) {
            let Some(d) = self.diags.items.get_mut(row) else { continue };
            let Some(&reason) = blocked.get(&site(d.span)) else { continue };
            if d.fix.take().is_none() { continue; }
            self.diags.items[row].msg = if let Refusal::Conflict(tag, ty, other) = reason {
                let (a, b) = self.conflict_labels(tag, ty, other);
                format!("unhandled error '{a}' conflicts with '{b}'. Use 'catch' on at least one call")
            } else {
                let tags = self.expr_err.get(&id).filter(|set| !set.is_empty())
                    .map(|set| format!("(s) '{}'", sigs::error_label(&self.types, set))).unwrap_or_default();
                let why = if matches!(reason, Refusal::Caller) { "A caller cannot propagate this error" }
                    else if matches!(reason, Refusal::Pending) { "A generic 'close' may call another specialization" }
                    else { "This call cannot propagate in every specialization" };
                format!("unhandled error{tags}. Use 'catch' here. {why}")
            };
        }
    }
}
