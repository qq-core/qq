mod methods;
mod tuples;

use super::collect::*;
use super::fx::{FnCtx, NO_TY};
use super::safety_util::{ModMeta, std_short_name};
use super::*;

#[inline]
pub(super) fn is_par_mod(m: ModMeta<'_>, mi: usize) -> bool {
    std_short_name(m, mi) == Some("par")
}

pub(super) fn send_container_args<'a>(types: &'a TypeArena, m: ModMeta<'_>, ty: TyId) -> Option<(&'a str, &'a [TyId])> {
    let Ty::Struct(sid) = *types.get(ty) else { return None };
    let (mi, orig, args) = types.structs[sid.0 as usize].generic_origin.as_ref()?;
    let ok = (orig == "Chan" && args.len() == 1 && std_short_name(m, *mi) == Some("sync"))
        || (orig == "SyncCell" && args.len() == 1 && std_short_name(m, *mi) == Some("cell"))
        || (is_par_mod(m, *mi)
            && matches!(
                orig.as_str(),
                "Future" | "Locked" | "Shared" | "SharedLock" | "OneShot" | "VoidJob" | "FnJob" | "JoinBox"
            ));
    ok.then_some((orig.as_str(), args.as_slice()))
}

impl Checker<'_> {
    pub(super) fn resolve_generic_type_node(
        &mut self,
        arena: &Arena,
        ctx: &FnCtx,
        base: ExprId,
        type_args: &[TypeExpr],
        span: Span,
    ) -> Option<TyId> {
        let ty = Self::generic_type_operand(arena, base, type_args, |prefix, item| {
            self.as_mod_prefix(arena, ctx, prefix, item).map(|(_, m)| m.to_owned())
        })?;
        Some(self.resolve_type_ctx(arena, ctx, &ty, span))
    }

    pub(super) fn generic_type_operand(
        arena: &Arena, base: ExprId, type_args: &[TypeExpr], prefix: impl FnOnce(ExprId, &str) -> Option<String>,
    ) -> Option<TypeExpr> {
        let (module, name) = match arena.get_expr(base).0 {
            Expr::Ident(n) => (None, n.clone()),
            Expr::Field { base, name } => (Some(prefix(*base, name)?), name.clone()),
            _ => return None,
        };
        Some(TypeExpr::Generic { module, name, args: type_args.to_vec() })
    }

    pub(super) fn resolve_generic_ref(
        &mut self,
        arena: &Arena,
        ctx: &mut FnCtx,
        id: ExprId,
        base: ExprId,
        type_args: &[TypeExpr],
    ) -> Option<FnId> {
        let span = arena.get_expr(id).1;
        let target = match arena.get_expr(base).0 {
            Expr::Ident(n) => {
                if self.generic_fns[ctx.module].contains_key(n) {
                    Some((ctx.module, n.clone()))
                } else {
                    self.resolve_imported_body(ctx, n, span, |s, m, n| s.generic_fns[m].contains_key(n))
                        .ok()
                        .flatten()
                        .map(|tmi| (tmi, n.clone()))
                }
            }
            Expr::Field { base: mb, name } => self
                .as_mod_prefix(arena, ctx, *mb, name)
                .and_then(|(tmi, _)| self.generic_fns[tmi].contains_key(name).then(|| (tmi, name.clone()))),
            _ => None,
        };
        let Some((tmi, name)) = target else {
            if ctx.report {
                self.diags.error("E108", span, "generic type arguments require a generic function or type");
            }
            return None;
        };
        let resolved = self.resolve_type_args_ctx(arena, ctx, type_args, span);
        self.check_privacy(ctx.module, tmi, &name, span, ctx.report);
        self.instantiate_fn(arena, tmi, &name, &resolved, span, ctx.report)
    }

    fn lambda_arity(&mut self, span: Span, want: usize, got: usize) {
        self.diags.error("E116", span, format!("wrong number of closure parameters. Expected {want}, found {got}"));
    }

    pub(super) fn lambda_param_types(
        &mut self,
        arena: &Arena,
        ctx: &FnCtx,
        params: &[LambdaParam],
        exp_params: Option<&[TyId]>,
        id: ExprId,
    ) -> Option<(Vec<TyId>, Option<TyId>)> {
        let mut ptys = Vec::with_capacity(params.len());
        let (mut missing, mut arity) = (false, false);
        let bounds = &self.closure_bounds;
        let slot = bounds.bad_lambda_inputs.get(&id).copied().filter(|&i| bounds.bad_inputs[i].direct);
        let want = slot.map(|i| bounds.bad_inputs[i].params.len())
            .or_else(|| exp_params.map(<[_]>::len));
        for (i, lp) in params.iter().enumerate() {
            // A rejected signature skips compatibility checks even for annotated inputs.
            if ctx.report && !arity && (slot.is_some() || lp.ty.is_none())
                && let Some(n) = want.filter(|&n| i >= n)
            {
                self.lambda_arity(lp.span, n, params.len());
                arity = true;
            }
            let input = slot.and_then(|k| self.closure_bounds.bad_inputs[k].params.get(i));
            let concrete = |&&t: &&TyId| t != NO_TY && t != self.types.error;
            let pt = if let Some(te) = &lp.ty {
                self.resolve_type_ctx(arena, ctx, te, lp.span)
            } else if let Some(&et) = exp_params.and_then(|ps| ps.get(i)).filter(concrete)
                .or_else(|| input.and_then(Option::as_ref).filter(concrete))
            {
                et
            } else {
                missing = true;
                if ctx.report && !arity && input != Some(&None) {
                    let msg = format!("cannot infer type for lambda parameter '{}' (add a type annotation)", lp.name);
                    self.diags.error("E116", lp.span, msg);
                }
                self.types.error
            };
            ptys.push(pt);
        }
        if slot.is_some() && let Some(n) = want.filter(|&n| params.len() < n) {
            if ctx.report { self.lambda_arity(arena.get_expr(id).1, n, params.len()); }
            return None;
        }
        let result = slot.and_then(|i| self.closure_bounds.bad_inputs[i].result);
        (!missing && !arity).then_some((ptys, result))
    }

    pub(super) fn check_lambda(
        &mut self,
        arena: &Arena,
        ctx: &mut FnCtx,
        id: ExprId,
        params: &[LambdaParam],
        body: &[StmtId],
        expected: Option<TyId>,
    ) -> TyId {
        let span = arena.get_expr(id).1;
        let (exp_params, exp_ret, exp_clos, exp_fnptr) =
            match expected.map(|t| self.types.get(self.types.unwrap_opts(t)).clone()) {
                Some(Ty::FnPtr { params: ep, ret: er, .. }) => {
                    (Some(ep), (er != NO_TY && er != self.types.error).then_some(er), None, true)
                }
                Some(Ty::Closure { params: ep, ret: er, effects, .. }) => {
                    (Some(ep), (er != NO_TY && er != self.types.error).then_some(er), Some(effects), false)
                }
                _ => (None, None, None, false),
            };
        let Some((ptys, result)) = self.lambda_param_types(arena, ctx, params, exp_params.as_deref(), id) else {
            return self.types.error;
        };
        let exp_ret = exp_ret.or(result);
        if !exp_fnptr {
            let caps = self.find_lambda_captures(arena, ctx, params, body, false);
            if exp_clos.is_some() || !caps.is_empty() {
                return self
                    .check_closure_lambda(arena, ctx, id, params, ptys, body, caps, exp_ret, exp_clos, expected, span);
            }
        }
        // An untyped pointer needs an inferred error set from a tracked body.
        if ctx.in_probe && expected.is_some() {
            let mut lctx = FnCtx::default();
            lctx.reset(None, ctx.module, None, false);
            lctx.in_probe = true;
            lctx.type_subst = ctx.type_subst.clone();
            lctx.push_scope();
            for (lp, &pt) in params.iter().zip(&ptys) {
                lctx.scopes.push((lp.name.clone(), pt));
            }
            let bt = self.check_lambda_body(arena, &mut lctx, body, exp_ret);
            let rty = exp_ret.unwrap_or_else(|| lctx.inferred_ret.unwrap_or(bt));
            if exp_ret.is_some() || !self.contains_void(rty) {
                let sig = self.types.fn_ptr(ptys, rty);
                return if exp_fnptr { self.probe_callback_type(sig, lctx.raised_errs, span) } else { sig };
            }
        }
        let key = (id, super::closure::LambdaKind::Pointer);
        let fid = if let Some(&(existing, _)) = self.lambda_fns.get(&key) {
            self.refresh_lambda_inputs(ctx, existing, &ptys, exp_ret, None);
            existing
        } else {
            let name = format!("__lam_{}", self.fns.len());
            let sig_params = params.iter().zip(&ptys).map(|(lp, &pt)| (lp.name.clone(), pt, false)).collect();
            let fid = self.register_lambda(ctx, body, span, name, sig_params, exp_ret);
            let mut lctx = FnCtx::default();
            lctx.reset(Some(fid), ctx.module, None, false);
            lctx.fn_pointer_misses = exp_fnptr.then(Vec::new);
            lctx.type_subst = ctx.type_subst.clone();
            lctx.push_scope();
            for (lp, &pt) in params.iter().zip(&ptys) {
                lctx.scopes.push((lp.name.clone(), pt));
            }
            self.lambda_fns.insert(key, (fid, Effects::EMPTY));
            let bt = self.check_lambda_body(arena, &mut lctx, body, exp_ret);
            if let Some(misses) = lctx.fn_pointer_misses.take() {
                for site in misses {
                    let Expr::Ident(n) = arena.get_expr(site).0 else { continue };
                    if ctx.binding(n).is_some() || n == "self" && (ctx.recv.is_some() || ctx.recv_enum.is_some()) {
                        self.fn_pointer_hints.insert((fid, site));
                    }
                }
            }
            let rty = exp_ret.unwrap_or_else(|| lctx.inferred_ret.unwrap_or(bt));
            let s = &mut self.fns[fid.0 as usize];
            s.ret = rty;
            s.inferred_effects = lctx.used_effects;
            fid
        };
        self.register_callback_result(id, fid);
        if let Some(to) = self.pointer_callback(ctx, id, fid, expected, span) {
            return to;
        }
        if ctx.report {
            let sig = &self.fns[fid.0 as usize];
            if sig.fallible || !sig.errs.is_empty() {
                self.diags.error("E116", span, "cannot convert fallible lambda to function pointer");
            }
            self.expr_res.insert(id, ExprRes::FnVal(fid));
        }
        self.fn_ptr_ty(fid)
    }

    pub(super) fn check_lambda_body(
        &mut self, arena: &Arena, ctx: &mut FnCtx, body: &[StmtId], expected: Option<TyId>,
    ) -> TyId {
        ctx.in_inf_ret_tail = expected.is_none();
        self.check_block(arena, ctx, body, expected)
    }

    pub(super) fn check_opt_try(&mut self, ctx: &mut FnCtx, id: ExprId, it: TyId, span: Span) -> TyId {
        let Ty::Opt(inner_ty) = *self.types.get(it) else { return it };
        // An inferred branch can supply an optional that has no type annotation of its own.
        self.checked_inline(it, span, ctx.report);
        if self.post_return(ctx, span, "optional '?' would return 'none' inside 'ens'. Use '??' for a local fallback") {
            return inner_ty;
        }
        ctx.note_return();
        let is_test = ctx.fn_id.is_some_and(|fid| self.fns[fid.0 as usize].is_test);
        let ok =
            is_test || ctx.fn_id.is_some_and(|fid| matches!(self.types.get(self.fns[fid.0 as usize].ret), Ty::Opt(_)));
        if !ok {
            if ctx.report && !ctx.in_defer {
                let opt = self.types.display(it);
                let msg = if let Some(fid) = ctx.fn_id {
                    let ret = self.fns[fid.0 as usize].ret;
                    if ret == self.types.error && self.diags.has_errors() {
                        return inner_ty;
                    }
                    format!(
                        "'?' on '{opt}' can return 'none', but this function returns '{}'. Use '(opt ?? fallback)'",
                        self.types.display(ret)
                    )
                } else {
                    format!(
                        "'?' on '{opt}' needs an enclosing function that can return 'none'. Use '(opt ?? fallback)'"
                    )
                };
                self.diags.error("E116", span, msg);
            }
            return inner_ty;
        }
        if is_test {
            self.register_tag_checked("none", span, ctx.report);
            if !ctx.raised_errs.contains("none") {
                ctx.raised_errs.insert("none".into());
            }
        }
        if ctx.report {
            self.expr_res.insert(id, ExprRes::OptTry);
        }
        inner_ty
    }

    pub(super) fn check_drop_val(&mut self, ctx: &mut FnCtx, call: &super::call::CallSite<'_>) -> TyId {
        self.check_arity(ctx, "drop_val", 1, call.args.len(), call.span);
        let mut cfid = None;
        if let Some(a0) = call.args.first() {
            let pt = self.check_expr(call.arena, ctx, a0.value, None);
            match *self.types.get(pt) {
                Ty::Ptr { is_const: true, .. } if ctx.report => {
                    self.diags.error("E114", call.arena.get_expr(a0.value).1, "'drop_val' requires a mutable pointer")
                }
                Ty::Ptr { is_const: false, inner } => {
                    if let Some(cf) = self.lookup_close_fn(call.arena, inner, call.span, ctx.report) {
                        cfid = Some(cf);
                        self.apply_close(ctx, cf, call.span, true);
                    }
                }
                _ if ctx.report && pt != self.types.error => self.diags.error(
                    "E116",
                    call.arena.get_expr(a0.value).1,
                    format!("'drop_val' expects '*T', got '{}'", self.types.display(pt)),
                ),
                _ => {}
            }
        }
        for a in call.args.iter().skip(1) {
            self.check_expr(call.arena, ctx, a.value, None);
        }
        if ctx.report {
            self.expr_res.insert(call.id, ExprRes::Builtin(Builtin::DropVal(cfid)));
        }
        self.types.void
    }
}
