use super::*;
use super::super::call::{CallSite, ResultUse};

#[derive(Clone, Copy, Default)]
pub(super) struct MethodUse<'a> {
    pub(super) site: Option<&'a CallSite<'a>>,
    pub(super) extra: &'a [TyId],
    pub(super) expected: Option<TyId>,
}

// Arguments and coalescing fallbacks need the same contextual literal checks.
// A complex expression stays unresolved. Running inference here would change the program.
fn value_fits(c: &Checker<'_>, ctx: &FnCtx, arena: &Arena, value: &Expr, payload: TyId, layers: usize) -> Option<bool> {
    let tys = &c.types;
    if payload == NO_TY || payload == tys.error { return None; }
    let ty = tys.unwrap_opts(payload);
    let integer = |v, neg| {
        let n = super::super::consts::ExactInt { mag: v, neg, ovf: false };
        match *tys.get(ty) {
            Ty::Int { bits, signed } => n.fits(bits, signed),
            Ty::Float { .. } => n.fits_float(ty == tys.f32_),
            _ => false,
        }
    };
    Some(match value {
        Expr::Int(v) => integer(*v, false),
        Expr::Unary { op: UnOp::Neg, inner } => match arena.get_expr(*inner).0 {
            Expr::Int(v) => integer(*v, true),
            Expr::Float(_) => tys.is_float(ty),
            _ => return None,
        },
        Expr::Float(_) => tys.is_float(ty),
        Expr::Char(_) => tys.can_widen(tys.u8_, payload),
        Expr::Str(_) => tys.can_widen(tys.str_, payload)
            || (ty == tys.bytes && (ctx.in_trust || ctx.declares_mem)),
        Expr::Bool(_) => ty == tys.bool_,
        Expr::None => layers != 0 || tys.is_opt(payload),
        Expr::Cast { ty: TypeExpr::Named(name), inner }
            if matches!(arena.get_expr(*inner).0, Expr::Int(_) | Expr::Float(_)) => {
            let cast = ctx.type_subst.get(name).copied().or_else(|| tys.scalar_by_name(name))?;
            if cast == NO_TY || !(tys.is_int(cast) || tys.is_float(cast)) { return None; }
            tys.can_widen(cast, payload)
        }
        Expr::Ident(name) => {
            let (_, local, kind) = ctx.local(name)?;
            let local = *local;
            if local == NO_TY || local == tys.error { return None; }
            // Widening alone does not account for immutable array storage.
            if kind.immutable() && !ctx.in_trust && !ctx.declares_mem && matches!(tys.get(local), Ty::Array { .. })
                && matches!(tys.get(ty), Ty::Slice { is_const: false, .. } | Ty::Bytes) { return Some(false); }
            if tys.can_widen(local, payload) || c.is_owner_view(local, payload) { return Some(true); }
            if (local == tys.u64_ && ty == tys.i64_) || matches!(tys.get(ty), Ty::Iface(_)) { return None; }
            // An optional local must match one of the template layers exactly.
            let mut ty = local;
            for _ in 0..layers {
                let Some(inner) = tys.unwrap_opt(ty) else { break };
                if inner == payload { return Some(true); }
                ty = inner;
            }
            false
        }
        _ => return None,
    })
}

fn effects_fit(c: &Checker<'_>, ctx: &FnCtx, mut effects: Effects, callee: Option<FnId>) -> bool {
    if let Some(id) = ctx.fn_id {
        let f = &c.fns[id.0 as usize];
        if f.is_private || f.is_test { return true; }
        effects = effects.diff(f.declared_effects);
        if !ctx.type_subst.is_empty() && let Some(fid) = callee {
            effects = effects.diff(c.forwarded_effects(ctx.fn_id, fid.0 as usize));
        }
    }
    if ctx.in_trust { effects = effects.diff(Effects::MEM); }
    effects.0 & Effects::ENFORCED.0 == 0
}

// An uninstantiated body can infer errors even without a written error set.
fn simple_body(arena: &Arena, f: &FnDecl) -> bool {
    let [id] = f.body[..] else { return f.body.is_empty() };
    let e = match arena.get_stmt(id).0 {
        Stmt::Expr(e) | Stmt::Return(Some(e)) => e,
        Stmt::Assign { target, value, .. } if matches!(arena.get_expr(*target).0, Expr::Ident(_)) => value,
        _ => return false,
    };
    matches!(arena.get_expr(*e).0, Expr::Ident(_) | Expr::Int(_) | Expr::Float(_) | Expr::Bool(_)
        | Expr::Char(_) | Expr::Str(_) | Expr::None)
}

impl<'a> MethodUse<'a> {
    fn result(self) -> ResultUse<'a> {
        self.site.map_or(ResultUse::Value, |site| site.result)
    }

    fn unconstrained(self) -> bool {
        self.expected.is_none() && matches!(self.result(), ResultUse::Value | ResultUse::Handled)
    }

    // Keep optional layers from a template without interning a speculative return type.
    fn result_fits(self, c: &Checker<'_>, ctx: &FnCtx, mut ret: TyId, mut layers: usize,
        mut fallible: bool) -> Option<bool> {
        if self.unconstrained() { return Some(true); }
        let tys = &c.types;
        if ret == NO_TY || ret == tys.error { return None; }
        let mut target = self.expected;
        let mut usage = self.result();
        loop {
            let optional = layers != 0 || tys.is_opt(ret);
            let fallback = match usage {
                ResultUse::Value | ResultUse::Handled => break,
                ResultUse::Coalesce(outer, rhs, next) => {
                    if !optional || fallible { return Some(false); }
                    target = outer;
                    usage = *next;
                    Some(rhs)
                }
                ResultUse::Propagate(next) => {
                    usage = *next;
                    if fallible {
                        if ctx.in_defer || ctx.in_ens { return Some(false); }
                        fallible = false;
                        continue;
                    }
                    if !optional { continue; }
                    if ctx.in_defer || ctx.in_ens || !ctx.fn_id.is_some_and(|id| {
                        let f = &c.fns[id.0 as usize];
                        f.is_test || (f.ret != NO_TY && tys.is_opt(f.ret))
                    }) { return Some(false); }
                    None
                }
            };
            if layers == 0 { ret = tys.unwrap_opt(ret)?; } else { layers -= 1; }
            if let Some(rhs) = fallback
                && !value_fits(c, ctx, self.site?.arena, rhs, ret, layers)? { return Some(false); }
        }
        let Some(mut want) = target.filter(|&t| t != NO_TY && t != tys.error && t != tys.void)
            else { return Some(true) };
        if ret == tys.void { return Some(false); }
        if layers == 0 {
            if tys.can_widen(ret, want) || c.is_owner_view(ret, want) { return Some(true); }
            // Checking whether a pointer implements an interface can instantiate methods.
            if matches!(tys.get(tys.unwrap_opts(want)), Ty::Iface(_))
                && matches!(tys.get(ret), Ty::Ptr { is_const: false, .. }) { return None; }
            return Some(false);
        }
        // Lifting can add outer layers, but cannot widen an optional payload.
        while let Some(inner) = tys.unwrap_opt(want) {
            layers = layers.saturating_sub(1);
            if layers == 0 && ret == inner { return Some(true); }
            want = inner;
        }
        Some(false)
    }

    fn template_type(self, c: &Checker<'_>, module: usize, args: &[TyId], f: &FnDecl,
        mut ret: &TypeExpr) -> Option<(TyId, usize)> {
        let mut layers = 0;
        while let TypeExpr::Opt(inner) = ret { layers += 1; ret = inner; }
        let ty = match ret {
            TypeExpr::Void => c.types.void,
            TypeExpr::Named(n) => {
                let lookup = |keys: &[String], values: &[TyId]| {
                    keys.iter().position(|k| k == n).map(|i| values.get(i).copied().unwrap_or(NO_TY))
                };
                lookup(&f.type_params, self.extra)
                    .or_else(|| lookup(c.modules[module].receiver_params(f), args))
                    .or_else(|| c.types.scalar_by_name(n))?
            }
            _ => return None,
        };
        Some((ty, layers))
    }

    fn template_fits(self, c: &Checker<'_>, ctx: &FnCtx, module: usize, args: &[TyId],
        f: &FnDecl) -> Option<bool> {
        let Some(site) = self.site else { return Some(true) };
        if !f.is_pkg && !f.name.starts_with('_') && !f.recv.as_ref().is_some_and(|n| c.modules[module].pkg_item(n)) {
            let effects = f.effects.iter().filter_map(|s| Effects::from_name(s)).fold(Effects::EMPTY, Effects::union);
            if !effects_fit(c, ctx, effects, None) { return Some(false); }
        }
        if f.fallible && matches!(site.result, ResultUse::Value | ResultUse::Coalesce(..)) { return Some(false); }
        let known = matches!(site.result, ResultUse::Handled) || (!f.fallible && simple_body(site.arena, f));
        if self.unconstrained() { return known.then_some(true); }
        let (ty, layers) = self.template_type(c, module, args, f, f.ret.as_ref()?)?;
        // A '?' can consume an inferred error instead of an optional layer.
        // Reject an uncertain method only if every possible result is incompatible.
        let fits = self.result_fits(c, ctx, ty, layers, f.fallible)?;
        if known { return Some(fits); }
        if fits { return None; }
        if !f.fallible && matches!(site.result, ResultUse::Propagate(_))
            && self.result_fits(c, ctx, ty, layers, true)? { return None; }
        Some(false)
    }

    fn arguments_fit(self, count: usize, index: impl Fn(&str) -> Option<usize>, default: impl Fn(usize) -> bool,
        fits: impl Fn(usize, &Arena, &Expr) -> Option<bool>) -> Option<bool> {
        let Some(site) = self.site else { return Some(true) };
        let args = site.args;
        if args.len() > count { return Some(false); }
        let named = args.iter().any(|a| a.name.is_some());
        if !named && args.len() < count && !default(args.len()) { return Some(false); }
        // Named arguments bind the first matching parameter, including repeated use parameters.
        let mut filled = if named { vec![false; count] } else { Vec::new() };
        let mut known = true;
        for (i, arg) in args.iter().enumerate() {
            let Some(slot) = arg.name.as_deref().map_or(Some(i), &index) else { return Some(false) };
            if named && std::mem::replace(&mut filled[slot], true) { return Some(false); }
            match fits(slot, site.arena, site.arena.get_expr(arg.value).0) {
                Some(true) => {}
                Some(false) => return Some(false),
                None => known = false,
            }
        }
        if filled.iter().enumerate().any(|(i, &used)| !used && !default(i)) { return Some(false); }
        known.then_some(true)
    }
}

impl Choice<'_> {
    // An unresolved candidate must not make another spelling look unambiguous.
    fn add_method(&mut self, name: &str, args: Option<bool>, result: Option<bool>) {
        match (args, result) {
            (Some(false), _) | (_, Some(false)) => {}
            (Some(true), Some(true)) => self.add(name),
            _ => self.ambiguous = true,
        }
    }

    fn method(&mut self, c: &Checker<'_>, ctx: &FnCtx, name: &str, fid: FnId, usage: MethodUse<'_>) {
        let sig = &c.fns[fid.0 as usize];
        if !c.method_hidden(ctx.module, fid, name) && near(self.want, name) {
            let args = usage.arguments_fit(sig.params.len(), |n| sig.param_index(n), |i| sig.default_of(i).is_some(),
                |i, arena, e| value_fits(c, ctx, arena, e, sig.params[i].1, 0));
            if args == Some(false) { return; }
            let fallible = sig.fallible || !sig.errs.is_empty();
            if let Some(site) = usage.site {
                if !effects_fit(c, ctx, sig.effective_effects(), Some(fid)) { return; }
                if fallible && matches!(site.result, ResultUse::Value) { return; }
                if fallible && matches!(site.result, ResultUse::Propagate(_))
                    && ctx.fn_id.is_some_and(|id| c.propagation_refusal(id, &sig.errs).is_some()) { return; }
            }
            self.add_method(name, args, usage.result_fits(c, ctx, sig.ret, 0, fallible));
        }
    }

    fn generic_methods(&mut self, c: &Checker<'_>, ctx: &FnCtx,
        (module, receiver, args): (usize, &str, &[TyId]),
        usage: MethodUse<'_>, instance: impl Fn(&str) -> Option<FnId>) {
        if module >= c.modules.len() { return; }
        let outside = ctx.module != module && c.modules[module].outside(&c.modules[ctx.module]);
        if outside && c.modules[module].pkg_item(receiver) { return; }
        for ((mi, recv, name), f) in &c.generic_methods {
            if *mi != module || recv != receiver || (ctx.module != module && name.starts_with('_'))
                || (outside && f.is_pkg)
                || (!usage.extra.is_empty() && usage.extra.len() != f.type_params.len())
                || !near(self.want, name)
            {
                continue;
            }
            if let Some(fid) = instance(name) {
                self.method(c, ctx, name, fid, usage);
            } else {
                let inputs = usage.arguments_fit(f.params.len(), |n| f.params.iter().position(|p| p.name == n),
                    |i| f.params[i].default.is_some(), |i, arena, e| {
                        let (ty, layers) = usage.template_type(c, module, args, f, &f.params[i].ty)?;
                        value_fits(c, ctx, arena, e, ty, layers)
                    });
                if inputs == Some(false) { continue; }
                self.add_method(name, inputs, usage.template_fits(c, ctx, module, args, f));
            }
        }
    }

    pub(super) fn fields(&mut self, c: &Checker<'_>, ctx: &FnCtx, sid: StructId, call: Option<MethodUse<'_>>) {
        let info = &c.types.structs[sid.0 as usize];
        let Some(usage) = call else {
            for (i, f) in info.fields.iter().enumerate() {
                if !c.field_hidden(ctx.module, sid, i) { self.add(&f.name); }
            }
            return;
        };
        let methods = &c.method_map[sid.0 as usize];
        if usage.extra.is_empty() {
            for (name, &fid) in methods { self.method(c, ctx, name, fid, usage); }
        }
        let (name, args) = info.generic_origin.as_ref()
            .map_or((&info.name, &[][..]), |(_, n, ts)| (n, ts.as_slice()));
        self.generic_methods(c, ctx, (info.module, name, args), usage, |name| {
            if usage.extra.is_empty() { return methods.get(name).copied(); }
            c.mono_methods.get(&(sid, name.to_owned(), usage.extra.to_vec())).copied()
        });
    }

    pub(super) fn enum_methods(&mut self, c: &Checker<'_>, ctx: &FnCtx, eid: EnumId, usage: MethodUse<'_>) {
        if usage.extra.is_empty() {
            for ((id, name), &fid) in &c.enum_method_map {
                if *id == eid { self.method(c, ctx, name, fid, usage); }
            }
        }
        let info = &c.types.enums[eid.0 as usize];
        let (name, args) = info.generic_origin.as_ref()
            .map_or((&info.name, &[][..]), |(_, n, ts)| (n, ts.as_slice()));
        self.generic_methods(c, ctx, (info.module, name, args), usage, |name| {
            if usage.extra.is_empty() { return c.enum_method_map.get(&(eid, name.to_owned())).copied(); }
            c.mono_enum_methods.get(&(eid, name.to_owned(), usage.extra.to_vec())).copied()
        });
    }
}
