use super::*;
use crate::ast::visit::Visit;

#[derive(Default)]
pub(super) struct Bindings {
    pub(super) inputs: FxMap<String, TyId>,
    pub(super) lifted: bool,
    numbers: FxMap<String, TyId>,
}

pub(in crate::check) fn param_type<'a>(params: &'a [Param], arg: &CallArg, i: usize) -> Option<&'a TypeExpr> {
    let slot = arg.name.as_ref().and_then(|n| params.iter().position(|p| p.name == *n)).unwrap_or(i);
    Some(&params.get(slot)?.ty)
}

pub(super) fn input_type<'a>(pt: &'a TypeExpr, expr: &Expr) -> &'a TypeExpr {
    if let (TypeExpr::Opt(t), Expr::Int(_)) = (pt, expr) { t } else { pt }
}

fn none_tail(a: &Arena, body: &[StmtId]) -> bool {
    let Some((&last, before)) = body.split_last() else { return false };
    let (Stmt::Expr(id) | Stmt::Return(Some(id))) = a.get_stmt(last).0 else { return false };
    if !matches!(a.get_expr(*id).0, Expr::None) { return false; }
    if before.is_empty() { return true; }
    let mut prefix = Prefix { arena: a, locals: Vec::new(), exits: false };
    prefix.block(before);
    !prefix.exits
}

// A return nested in an initializer also belongs to this callback. A
// nested lambda has its own result and must not constrain the outer one.
struct Prefix<'a> { arena: &'a Arena, locals: Vec<&'a str>, exits: bool }

impl<'a> Visit<'a> for Prefix<'a> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}
    fn bind_typed(&mut self, _: &'a str, _: Option<&'a TypeExpr>) {}
    fn expr(&mut self, id: ExprId) {
        match self.arena.get_expr(id).0 {
            Expr::Lambda { .. } => {}
            Expr::Try(_) => self.exits = true,
            expr if !self.exits => self.children(expr),
            _ => {}
        }
    }
    fn block(&mut self, body: &[StmtId]) {
        self.exits |= body.iter().any(|&s| matches!(self.arena.get_stmt(s).0,
            Stmt::Return(_) | Stmt::Fail(_) | Stmt::UseBind { .. } | Stmt::With(_) | Stmt::Defer(_)
            | Stmt::Guard { action: GuardAction::Return(_) | GuardAction::Fail(_), .. }));
        if !self.exits { self.walk_block(body); }
    }
}

pub(super) fn named_payload_pattern(ty: &TypeExpr) -> Option<&ErrSetExpr> {
    match ty {
        TypeExpr::FnPtr { err_set: Some(errors), .. }
        | TypeExpr::Closure { owned: false, err_set: Some(errors), .. } if !errors.payloads.is_empty() => Some(errors),
        _ => None,
    }
}

impl Checker<'_> {
    fn integer_literal(arena: &Arena, id: ExprId) -> Option<u64> {
        match arena.get_expr(id).0 {
            Expr::Int(n) => Some(*n),
            Expr::Unary { op: UnOp::Neg, inner } if matches!(arena.get_expr(*inner).0, Expr::Int(0)) => Some(0),
            _ => None,
        }
    }

    // Input magnitudes bound a returned parameter. A default or computation can require a wider type.
    pub(super) fn literal_call(call: &CallSite<'_>, f: &FnDecl, name: &str) -> Option<u64> {
        if call.args.len() != f.params.len() || !f.reqs.is_empty() || !f.ens.is_empty() { return None; }
        let [stmt] = f.body.as_slice() else { return None };
        let (Stmt::Expr(id) | Stmt::Return(Some(id))) = call.arena.get_stmt(*stmt).0 else { return None };
        let Expr::Ident(v) = call.arena.get_expr(*id).0 else { return None };
        if !f.params.iter().any(|p| &p.name == v && matches!(&p.ty, TypeExpr::Named(n) if n == name)) { return None; }
        let mut max = None;
        for (i, a) in call.args.iter().enumerate() {
            let pt = param_type(&f.params, a, i)?;
            if !super::super::mono::mentions(pt, name) { continue; }
            // A nested call or structured input binds the slot before a result hint reaches it.
            if !matches!(pt, TypeExpr::Named(_)) { return None; }
            max = Some(Self::integer_literal(call.arena, a.value)?.max(max.unwrap_or(0)));
        }
        max
    }

    // Track all nonnegative leaves so a peer can supply a type only when each value fits.
    fn literal_tail(&self, arena: &Arena, body: &[StmtId], depth: u8, tail: bool) -> Option<u64> {
        if depth > 32 || tail && body.is_empty() { return None; }
        let mut prefix = Prefix { arena, locals: Vec::new(), exits: false };
        let mut max = 0;
        for (i, &s) in body.iter().enumerate() {
            let result = tail && i + 1 == body.len();
            let literal = |b: &[StmtId]| self.literal_tail(arena, b, depth + 1, result);
            match arena.get_stmt(s).0 {
                Stmt::Expr(e) if result => return Some(max.max(self.literal_value(arena, *e, depth)?)),
                Stmt::Return(Some(e)) => max = max.max(self.literal_value(arena, *e, depth)?),
                Stmt::Match { scrut, arms } => {
                    prefix.expr(*scrut);
                    for a in arms { max = max.max(literal(&a.body)?); }
                }
                Stmt::If { cond, then_body, elifs, else_body, .. } => {
                    prefix.expr(*cond);
                    max = max.max(literal(then_body)?).max(literal(else_body)?);
                    for (_, e, b) in elifs { prefix.expr(*e); max = max.max(literal(b)?); }
                }
                _ if result => return None,
                _ => prefix.block(&[s]),
            }
            if prefix.exits { return None; }
        }
        Some(max)
    }

    // Only bare literals take an operand hint throughout a sum. The total
    // bounds every intermediate value, unlike a quotient or a masked result.
    fn literal_sum(arena: &Arena, id: ExprId, depth: u8) -> Option<u64> {
        if depth > 32 { return None; }
        match arena.get_expr(id).0 {
            Expr::Int(n) => Some(*n),
            Expr::Binary { op: BinOp::Add, lhs, rhs } =>
                Self::literal_sum(arena, *lhs, depth + 1)?.checked_add(Self::literal_sum(arena, *rhs, depth + 1)?),
            _ => None,
        }
    }

    fn literal_value(&self, arena: &Arena, id: ExprId, depth: u8) -> Option<u64> {
        if depth > 32 { return None; }
        let literal = |b: &[StmtId]| self.literal_tail(arena, b, depth + 1, true);
        let falls_through = |e| {
            let mut prefix = Prefix { arena, locals: Vec::new(), exits: false };
            prefix.expr(e);
            (!prefix.exits).then_some(())
        };
        match arena.get_expr(id).0 {
            Expr::Call { .. } => {
                let &max = self.callbacks.contextual_calls.get(&id)?;
                falls_through(id)?;
                Some(max)
            }
            Expr::Binary { op: BinOp::Add, .. } if self.expr_ty[id.0 as usize] == self.types.u64_ => Self::literal_sum(arena, id, depth),
            Expr::MatchExpr { scrut, arms } => {
                falls_through(*scrut)?;
                arms.iter().try_fold(0, |m, a| Some(literal(&a.body)?.max(m)))
            }
            Expr::IfExpr { cond, then_body, elifs, else_body, .. } => {
                falls_through(*cond)?;
                let max = literal(then_body)?.max(literal(else_body)?);
                elifs.iter().try_fold(max, |m, (_, e, b)| {
                    falls_through(*e)?;
                    Some(literal(b)?.max(m))
                })
            }
            _ => Self::integer_literal(arena, id),
        }
    }

    pub(super) fn match_type_expr(
        &self, tparams: &[String], pat: &TypeExpr, actual: TyId, out: &mut FxMap<String, TyId>,
    ) {
        self.match_pattern(tparams, pat, actual, None, out, None);
    }

    pub(super) fn match_pattern(
        &self, tparams: &[String], pat: &TypeExpr, actual: TyId, probe: Option<(&Arena, &Expr)>,
        out: &mut FxMap<String, TyId>, numbers: Option<&FxMap<String, TyId>>,
    ) {
        if actual == NO_TY || actual == self.types.error { return; }
        // Inferred parameters repeat the input hint. Only annotations constrain the call.
        let lambda = probe.and_then(|(a, expr)| match expr {
            Expr::Lambda { params, body, .. } => Some((a, params, body)),
            _ => None,
        });
        let explicit = |i: usize| lambda.is_none_or(|(_, ps, _)| ps.get(i).is_some_and(|p| p.ty.is_some()));
        let defer = |p: &TypeExpr, ty| ty != NO_TY && lambda.is_some_and(|(a, _, b)| self.types.is_int(ty)
            || ty == self.types.f32_ && matches!(p, TypeExpr::Named(n)
                if numbers.and_then(|v| v.get(n)) == Some(&self.types.f64_))
            || matches!(p, TypeExpr::Opt(_)) && self.types.is_opt(ty) && none_tail(a, b));
        let concrete = actual;
        let actual = if let TypeExpr::Closure { owned: true, params, ret, err_set, .. } = pat {
            if let Some(sig) = self.types.erased_signature(actual) { sig } else {
                let Ty::Struct(sid) = *self.types.get(actual) else { return };
                let Some(id) = self.types.owned_invoke(sid) else { return };
                let f = &self.fns[id.0 as usize];
                for (i, (p, &(_, t, _))) in params.iter().zip(&f.params).enumerate() {
                    if explicit(i) { self.match_type_expr(tparams, p, t, out); }
                }
                if let Some(r) = ret && f.ret != self.types.void && !defer(r, f.ret) { self.match_type_expr(tparams, r, f.ret, out); }
                if let Some(pattern) = err_set { self.match_error_payloads(tparams, pattern, &f.errs, out); }
                return;
            }
        } else { actual };
        match (pat, self.types.get(actual)) {
            (TypeExpr::Named(n), _) if tparams.iter().any(|p| p == n) => { out.entry(n.clone()).or_insert(actual); }
            (TypeExpr::Ptr { inner: pi, .. }, Ty::Ptr { inner: ai, .. })
            | (TypeExpr::Slice { inner: pi, .. }, Ty::Slice { inner: ai, .. } | Ty::Array { inner: ai, .. })
            | (TypeExpr::Array { inner: pi, .. }, Ty::Array { inner: ai, .. })
            | (TypeExpr::Opt(pi), Ty::Opt(ai)) => self.match_type_expr(tparams, pi, *ai, out),
            (TypeExpr::Slice { inner: pi, .. }, Ty::Str | Ty::Bytes) => {
                self.match_type_expr(tparams, pi, self.types.u8_, out);
            }
            (TypeExpr::Slice { is_const: true, inner: pi }, _) if let Some((_, _, elem)) = self.vec_buf_elem(actual) =>
                self.match_type_expr(tparams, pi, elem, out),
            (TypeExpr::Generic { name, args, .. }, ty) => {
                let origin = match ty {
                    Ty::Struct(s) => &self.types.structs[s.0 as usize].generic_origin,
                    Ty::Enum(e) => &self.types.enums[e.0 as usize].generic_origin,
                    _ => return,
                };
                if let Some((_, tn, aa)) = origin && tn == name {
                    for (p, &a) in args.iter().zip(aa) { self.match_type_expr(tparams, p, a, out); }
                }
            }
            (TypeExpr::FnPtr { params, ret, err_set, .. }, Ty::FnPtr { params: pp, ret: r, .. })
            | (TypeExpr::Closure { params, ret, err_set, .. }, Ty::Closure { params: pp, ret: r, .. })
            | (TypeExpr::Closure { params, ret, err_set, owned: false, .. }, Ty::FnPtr { params: pp, ret: r, .. }) => {
                for (i, (p, &a)) in params.iter().zip(pp).enumerate() {
                    if explicit(i) { self.match_type_expr(tparams, p, a, out); }
                }
                if let Some(p) = ret && !defer(p, *r) { self.match_type_expr(tparams, p, *r, out); }
                let owned = || self.types.erased_errors(concrete)?.closed_tags();
                if let Some(pattern) = err_set && let Some(errors) = self.callback_tags(concrete).or_else(owned) {
                    self.match_error_payloads(tparams, pattern, errors, out);
                }
            }
            (TypeExpr::Tuple(pe), Ty::Struct(sid))
                if self.types.structs[sid.0 as usize].name.starts_with("__tup$")
                    && pe.len() == self.types.structs[sid.0 as usize].fields.len() =>
            {
                for (p, f) in pe.iter().zip(&self.types.structs[sid.0 as usize].fields) {
                    self.match_type_expr(tparams, p, f.ty, out);
                }
            }
            _ => {}
        }
    }

    // A lambda can widen integers or wrap a result in an optional. Collect
    // peers only after exact constraints, independently of argument order.
    fn infer_peer(&self, inp: &InferInput<'_>, name: &str, hints: bool) -> Option<(TyId, bool)> {
        let (mut candidate, mut unsigned, mut literal) = (None, None, None);
        let (mut max, mut direct, mut float) = (0, false, false);
        for (i, (arg, &ty)) in inp.args.iter().zip(inp.arg_tys).enumerate() {
            let expr = inp.arena.get_expr(arg.value).0;
            let Some(pt) = param_type(inp.params, arg, i) else { continue };
            if let Expr::Int(n) = expr && matches!(input_type(pt, expr), TypeExpr::Named(t) if t == name) { max = max.max(*n); }
            let got = if !matches!(expr, Expr::Int(_) | Expr::None) && let TypeExpr::Opt(inner) = pt
                && matches!(inner.as_ref(), TypeExpr::Named(n) if n == name)
                && ty != NO_TY && ty != self.types.error && ty != self.types.void && !self.types.is_opt(ty)
            {
                if matches!(expr, Expr::Float(_)) { float = true; continue; }
                if self.types.is_int(ty) && let Some(n) = self.literal_value(inp.arena, arg.value, 0) {
                    max = max.max(n);
                    if literal != Some(self.types.i64_) { literal = Some(ty); }
                    continue;
                }
                ty
            } else {
                let Expr::Lambda { body, move_captures, .. } = expr else { continue };
                let (result, got, body) = match (pt, self.types.get(ty)) {
                    (TypeExpr::FnPtr { ret: Some(r), .. }, Ty::FnPtr { ret, .. })
                    | (TypeExpr::Closure { owned: false, ret: Some(r), .. }, Ty::FnPtr { ret, .. })
                    | (TypeExpr::Closure { owned: false, ret: Some(r), .. }, Ty::Closure { ret, .. }) => (r, *ret, body),
                    (TypeExpr::Closure { owned: true, ret: Some(r), .. }, Ty::Struct(sid)) if *move_captures => {
                        let Some(invoke) = self.types.owned_invoke(*sid) else { continue };
                        let fi = invoke.0 as usize;
                        (r, self.fns[fi].ret, &self.fn_bodies[fi].4)
                    }
                    _ => continue,
                };
                let (inner, wrap) = match result.as_ref() {
                    TypeExpr::Opt(t) => (t.as_ref(), true),
                    t => (t, false),
                };
                if !matches!(inner, TypeExpr::Named(n) if n == name) { continue; }
                if got == NO_TY || got == self.types.error || got == self.types.void { continue; }
                if self.types.is_opt(got) && wrap && none_tail(inp.arena, body) { continue; }
                if self.types.is_opt(got) { return None; }
                if (got == self.types.i64_ || got == self.types.u64_) && let Some(n) = self.literal_tail(inp.arena, body, 0, true) {
                    max = max.max(n);
                    if literal != Some(self.types.i64_) { literal = Some(got); }
                    continue;
                }
                direct |= !wrap && !hints;
                got
            };
            // A later, wider signed type can accept both earlier candidates.
            if self.types.is_int(got) && !self.types.is_signed(got) {
                unsigned = Some(unsigned.map_or(got, |t| self.unify_ty(t, got)));
                continue;
            }
            candidate = Some(match candidate {
                Some(t) if self.types.is_float(t) && self.types.is_float(got)
                    || self.types.is_signed(t) && self.types.is_signed(got) => self.unify_ty(t, got),
                Some(t) if self.types.is_float(t) && self.types.is_int(got) => t,
                Some(t) if self.types.is_float(got) && self.types.is_int(t) => got,
                Some(t) if t != got => return None,
                _ => got,
            });
        }
        // A float literal can take a typed peer's precision.
        if float && candidate.is_none() { candidate = Some(self.types.f64_); }
        // Literal peers can supply a missing parameter hint without fixing the result.
        let Some(mut ty) = candidate.or(unsigned) else { return literal.filter(|_| hints).map(|t| (t, false)) };
        if unsigned.is_some() && !self.types.is_int(ty) && !self.types.is_float(ty) { return None; }
        // Keep the width of an unbounded call even when its peer supplies the sign.
        if unsigned == Some(self.types.u64_) && self.types.is_signed(ty) { ty = self.types.i64_; }
        if self.integer_max(ty).is_some_and(|limit| max > limit) {
            let wide = if self.types.is_signed(ty) { self.types.i64_ } else { self.types.u64_ };
            if max <= self.integer_max(wide)? { ty = wide; }
        }
        // Final argument checking rejects an incompatible typed value.
        Some((ty, direct))
    }

    pub(super) fn numeric_hint(
        &self, ctx: &FnCtx, inp: &InferInput<'_>, i: usize, pt: &TypeExpr, context: bool, literals: bool,
    ) -> (bool, bool) {
        use super::super::numeric::Rank;
        let at = inp.arg_tys[i];
        let id = inp.args[i].value;
        let expr = inp.arena.get_expr(id).0;
        let peer = !literals && inp.args.len() > 1 && matches!(pt, TypeExpr::Named(_))
            && [self.types.u64_, self.types.i64_, self.types.f64_].contains(&at);
        let flexible = (context || peer) && matches!(expr, Expr::Ident(_) | Expr::Field { .. } | Expr::Unary { op: UnOp::Neg, .. })
            && matches!(self.rank(inp.arena, ctx, id), Rank::Positive | Rank::Negative | Rank::Float);
        let hint = flexible || context && (matches!(self.types.get(at), Ty::Closure { .. })
            || matches!(expr, Expr::Binary { .. }) && self.rank(inp.arena, ctx, id) == Rank::Float);
        (hint, flexible && peer)
    }

    // Only a bare numeric argument can widen. A nested type is an exact constraint.
    pub(super) fn bind_numeric(
        &self, inp: &InferInput<'_>, pt: &TypeExpr, at: TyId, flexible: bool,
        out: &mut FxMap<String, TyId>, inputs: &mut FxMap<String, TyId>,
    ) -> bool {
        let TypeExpr::Named(n) = pt else { return false };
        if out.contains_key(n) || at == self.types.error { return false; }
        if flexible {
            self.match_type_expr(inp.tparams, pt, at, inputs);
        } else if let Some(&fallback) = inputs.get(n) {
            out.insert(n.clone(), self.numeric_peer(fallback, Some(at)));
        } else { return false; }
        true
    }

    // An integer result may itself be an untyped constant. Preserve the sign and floating inputs.
    fn numeric_peer(&self, fallback: TyId, peer: Option<TyId>) -> TyId {
        let Some(t) = peer else { return fallback };
        if self.types.can_widen(t, fallback) { return fallback; }
        if self.types.is_int(t) && (fallback == self.types.f64_ || fallback == self.types.i64_ && !self.types.is_signed(t)) {
            return fallback;
        }
        t
    }

    pub(super) fn commit_numeric_inputs(&self, inp: &InferInput<'_>, out: &mut FxMap<String, TyId>, b: &mut Bindings, wait: bool) {
        b.inputs.retain(|name, &mut fallback| {
            if out.contains_key(name) { return false; }
            if wait && !inp.ret_exp.is_some_and(|(ret, _)| super::super::mono::mentions(ret, name)) {
                b.numbers.insert(name.clone(), fallback);
                return true;
            }
            out.insert(name.clone(), fallback);
            false
        });
    }

    pub(super) fn provisional_inputs(&self, inp: &InferInput<'_>, inputs: &mut FxMap<String, TyId>) {
        for name in inp.tparams {
            if let Some((ty, _)) = self.infer_peer(inp, name, true) { inputs.insert(name.clone(), ty); }
        }
    }

    // The initial pass already bound every other input. Replaying them here
    // would let an earlier callback displace a provisional numeric default.
    pub(super) fn bind_deferred(&self, inp: &InferInput<'_>, out: &mut FxMap<String, TyId>, deferred: impl Fn(ExprId) -> bool, pending: &Bindings) {
        for (i, (a, &ty)) in inp.args.iter().zip(inp.arg_tys).enumerate() {
            if !deferred(a.value) || self.contains_void(ty) { continue; }
            if let Some(pt) = param_type(inp.params, a, i) {
                self.match_pattern(inp.tparams, pt, ty, Some((inp.arena, inp.arena.get_expr(a.value).0)), out, Some(&pending.numbers));
            }
        }
    }

    pub(super) fn bind_results(&self, inp: &InferInput<'_>, out: &mut FxMap<String, TyId>, b: &mut Bindings) {
        for name in inp.tparams {
            if out.contains_key(name) { continue; }
            if let Some(&fallback) = b.numbers.get(name) {
                let peer = self.infer_peer(inp, name, false).map(|p| p.0);
                out.insert(name.clone(), self.numeric_peer(fallback, peer));
                continue;
            }
            let Some((ty, direct)) = self.infer_peer(inp, name, false) else { continue };
            if direct { out.insert(name.clone(), ty); }
            else { b.inputs.insert(name.clone(), ty); }
        }
    }

    // Keep an already compatible default. Otherwise let typed arguments bind
    // the slot before using the destination for a literal or closure.
    pub(super) fn infer_hint(&self, inp: &InferInput<'_>, pt: &TypeExpr, at: TyId, out: &mut FxMap<String, TyId>, apply: bool) -> bool {
        let Some((ret, exp)) = inp.ret_exp else { return false };
        let (pt, raw) = match (pt, self.types.get(at)) {
            (TypeExpr::Opt(p), Ty::Opt(t)) => (p.as_ref(), *t),
            _ => (pt, at),
        };
        let TypeExpr::Named(name) = pt else { return false };
        if out.contains_key(name) || !inp.tparams.contains(name) { return false; }
        let hint = if let TypeExpr::Named(n) = ret {
            if n != name || self.types.can_widen(raw, exp) { return false; }
            if self.types.is_opt(at) { exp } else { self.types.unwrap_opts(exp) }
        } else {
            let mut hints = FxMap::default();
            self.match_type_expr(inp.tparams, ret, exp, &mut hints);
            let Some(&t) = hints.get(name) else { return false };
            t
        };
        let inner = self.types.unwrap_opts(hint);
        let fits = if matches!(self.types.get(raw), Ty::Closure { .. }) {
            matches!(ret, TypeExpr::Generic { .. }) && matches!(self.types.get(hint), Ty::Closure { .. }) && self.types.can_widen(raw, hint)
        } else if self.types.is_opt(at) { !self.types.is_opt(raw) || self.types.is_opt(hint) }
            else { self.types.is_float(inner) || (self.types.is_int(inner) && self.types.is_int(raw)) };
        if !fits || hint == raw || hint == self.types.void || hint == self.types.error { return false; }
        if apply { out.insert(name.clone(), hint); }
        true
    }

    pub(super) fn match_error_payloads(
        &self, tparams: &[String], pattern: &ErrSetExpr, errors: &ErrSet, out: &mut FxMap<String, TyId>,
    ) {
        for (slot, payload, _) in &pattern.payloads {
            if let Some(tag) = pattern.add.get(*slot) && let Some(ty) = errors.payload(tag) {
                self.match_type_expr(tparams, payload, ty, out);
            }
        }
    }
}

// Probes only share scalar results during one generic call with stable bindings.
fn stable_arg(arena: &Arena, id: ExprId) -> bool {
    match arena.get_expr(id).0 {
        Expr::Call { callee, args, .. } => matches!(arena.get_expr(*callee).0, Expr::Ident(_))
            && args.iter().all(|a| stable_arg(arena, a.value)),
        Expr::Unary { inner, .. } | Expr::Cast { inner, ty: TypeExpr::Named(_) } => stable_arg(arena, *inner),
        Expr::Binary { lhs, rhs, .. } => stable_arg(arena, *lhs) && stable_arg(arena, *rhs),
        Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Ident(_) => true,
        _ => false,
    }
}

fn composite(expr: &Expr) -> bool {
    matches!(expr, Expr::Call { .. } | Expr::Unary { .. } | Expr::Binary { .. } | Expr::Cast { .. })
}

impl Checker<'_> {
    pub(in crate::check) fn begin_probes(&self, ctx: &mut FnCtx, call: &CallSite<'_>) -> bool {
        if ctx.argument_probes.is_some() || !call.type_args.is_empty() || self.callbacks.in_named_probe
            || !call.args.iter().any(|a| composite(call.arena.get_expr(a.value).0))
            || !stable_arg(call.arena, call.id)
        {
            return false;
        }
        ctx.argument_probes = Some((call.id, Vec::new()));
        true
    }

    // Direct arguments are probed once. Only nested calls can reuse a probe.
    pub(super) fn probe_argument(&mut self, arena: &Arena, ctx: &mut FnCtx, call: ExprId, id: ExprId) -> TyId {
        let Some((root, saved)) = &ctx.argument_probes else { return self.check_expr(arena, ctx, id, None) };
        if call == *root || id.0 >= root.0 || self.callbacks.in_named_probe || !composite(arena.get_expr(id).0) {
            return self.check_expr(arena, ctx, id, None);
        }
        let i = (root.0 - id.0 - 1) as usize;
        let idx = id.0 as usize;
        if let Some(&ty) = saved.get(i) && ty != NO_TY && self.expr_ty[idx] == ty && !self.expr_has_err[idx] {
            return ty;
        }
        let ty = self.check_expr(arena, ctx, id, None);
        if ty != NO_TY && (self.types.is_int(ty) || self.types.is_float(ty) || ty == self.types.bool_)
            && !self.expr_has_err[idx] && let Some((_, saved)) = &mut ctx.argument_probes
        {
            if saved.len() <= i { saved.resize(i + 1, NO_TY); }
            saved[i] = ty;
        }
        ty
    }
}
