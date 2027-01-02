mod coalesce;
mod member;
mod name;
mod place;

use super::call::ResultUse;
use super::collect::*;
use super::fx::*;
use super::stmt::IfParts;
use super::*;

// A peer guides arithmetic, but cannot force a generic call to narrow.
pub(super) const MODE_PEER: u8 = 32;
// Only the result of a floating comparison operand carries both flags.
pub(super) const MODE_FLOAT: u8 = super::consts::MODE_CMP | MODE_PEER;
const MODE_BRACED_FALLBACK: u8 = 128;

impl Checker<'_> {
    #[inline]
    pub(super) fn check_expr(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, expected: Option<TyId>) -> TyId {
        self.check_expr_inner(arena, ctx, id, expected, MODE_VAL)
    }

    #[inline]
    pub(super) fn check_expr_inner(
        &mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, expected: Option<TyId>, mode: u8
    ) -> TyId {
        let usage = if mode & (MODE_ALLOW_ERR | MODE_DISCARD) == 0 { ResultUse::Value } else { ResultUse::Handled };
        self.check_operand(arena, ctx, id, expected, mode, usage)
    }

    fn check_operand(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, expected: Option<TyId>,
        mode: u8, result: ResultUse<'_>) -> TyId {
        let (e, span) = arena.get_expr(id);
        let float = mode & MODE_FLOAT == MODE_FLOAT;
        let (expected, mode) = if float {
            (self.float_tail(arena, ctx, id, expected), mode & !super::consts::MODE_CMP)
        } else { (expected, mode) };
        let as_callee = mode & MODE_CALLEE != 0;
        if matches!(e, Expr::Call { .. } | Expr::Catch { .. }) { self.clear_expr_err(id); }
        let exp_in = self.unwrap_exp(expected);
        let before = self.diags.items.len();
        let saved_tail = (ctx.in_inf_ret_tail, ctx.discard_tail, ctx.tail_mode);
        let disc = mode & (MODE_DISCARD | MODE_STMT);
        let peer = if mode & (super::consts::MODE_CMP | MODE_PEER) != 0 { MODE_PEER } else { MODE_VAL };
        let float = float && exp_in != Some(self.types.f32_);
        let value_mode = if float { MODE_FLOAT } else { peer };
        let block = matches!(e, Expr::IfExpr { .. } | Expr::MatchExpr { .. } | Expr::Trust { .. } | Expr::Catch { .. });
        if block {
            (ctx.in_inf_ret_tail, ctx.discard_tail) = (disc == 0, disc != 0);
            ctx.tail_mode = mode & MODE_CAUGHT;
            if float || (!matches!(e, Expr::Catch { .. }) && (expected.is_none() || peer != 0)) {
                ctx.tail_mode |= if float { MODE_FLOAT } else { MODE_PEER };
            }
        }
        let ty = match e {
            Expr::Int(v) => self.check_literal(ctx, id, *v, false, exp_in, span),
            Expr::Float(_) => exp_in.filter(|&t| self.types.is_float(t)).unwrap_or(self.types.f64_),
            Expr::Bool(_) => self.types.bool_,
            Expr::Char(_) => self.types.u8_,
            Expr::Str(_) => if exp_in == Some(self.types.bytes) && (ctx.in_trust || ctx.declares_mem) {
                self.types.bytes
            } else {
                self.types.str_
            },
            Expr::FStr(parts) => self.check_fstr(arena, ctx, id, parts, span),
            Expr::None => {
                if ctx.report { self.expr_res.insert(id, ExprRes::None); }
                match expected {
                    Some(t) if t == self.types.error || self.types.is_opt(t) => t,
                    _ => self.types.opt(self.types.u64_),
                }
            }
            Expr::DotIdent(vname) => self.check_dot_ident(ctx, id, vname, exp_in, as_callee, span),
            Expr::Ident(name) => self.check_ident(arena, ctx, id, name, (exp_in, mode), span),
            Expr::ArrayLit(elems) => self.check_array_lit(arena, ctx, id, elems, exp_in),
            Expr::Unary { op, inner } if *op == UnOp::Neg && matches!(arena.get_expr(*inner).0, Expr::Int(_)) => {
                let Expr::Int(v) = *arena.get_expr(*inner).0 else { unreachable!() };
                let t = self.check_literal(ctx, *inner, v, true, exp_in, span);
                self.expr_ty[inner.0 as usize] = t;
                t
            }
            Expr::Unary { op, inner } => {
                if *op == UnOp::Neg && let Some(t) = self.try_neg_untyped(arena, ctx, *inner, exp_in, mode, span) {
                    t
                } else {
                    let it = self.check_expr_inner(
                        arena, ctx, *inner,
                        if *op == UnOp::Not { Some(self.types.bool_) } else { exp_in.or(expected) },
                        if *op == UnOp::Neg { value_mode } else { peer }
                    );
                    if ctx.report && matches!(op, UnOp::Neg | UnOp::BitNot)
                        && matches!(self.types.get(it), Ty::Ptr { .. }) {
                        self.diags.error("E116", span, "invalid unary operator on pointer type");
                    }
                    if ctx.report && *op == UnOp::BitNot && self.types.is_float(it) {
                        self.diags.error("E116", span, "invalid bitwise operator on float");
                    }
                    let logical = *op == UnOp::Not;
                    let valid = self.check_operands(ctx, &[it], span, before, logical);
                    if logical { self.types.bool_ } else if valid { it } else { self.types.error }
                }
            }
            Expr::Binary { .. } | Expr::ChainedCmp { .. } | Expr::InList { .. }
                if exp_in.is_some_and(|t| self.types.erased_signature(t).is_some())
                    && self.invalid_move_header(arena, ctx, id) => self.types.error,
            Expr::Binary { op, lhs, rhs } => self.check_binary(arena, ctx, *op, *lhs, *rhs, exp_in, span, value_mode),
            Expr::ChainedCmp { vals, .. } => self.check_comparisons(arena, ctx, vals.iter().copied(), false),
            Expr::InList { val, items } =>
                self.check_comparisons(arena, ctx, std::iter::once(*val).chain(items.iter().copied()), true),
            Expr::Field { base, name } => self.check_field(arena, ctx, id, *base, name, (exp_in, mode)),
            Expr::Call { .. } => self.check_call(arena, ctx, id, expected, peer == MODE_VAL, result),
            Expr::Index { base, idx, checked } => {
                let bt = self.check_expr(arena, ctx, *base, None);
                let vb = self.vec_buf_elem(bt);
                if vb.is_none() && matches!(self.types.get(bt), Ty::Ptr { .. }) {
                    ctx.used_effects = ctx.used_effects.union(Effects::MEM);
                    if *checked && ctx.report {
                        self.diags.error("E116", span,
                            "checked indexing requires a length, but raw pointers have none");
                    }
                }
                let et_opt = vb.map(|x| x.2).or_else(|| self.types.elem_ty(bt));
                if et_opt.is_some() {
                    self.check_bound(arena, ctx, *idx, "index");
                } else {
                    self.check_expr(arena, ctx, *idx, None);
                }
                let et = et_opt.unwrap_or_else(|| {
                    if ctx.report && bt != self.types.error {
                        let hint = self.index_hint(bt);
                        self.diags.error("E116", span,
                            format!("cannot index value of type '{}'{}", self.types.display(bt), hint));
                    }
                    self.failed_projection(ctx, bt)
                });
                if !self.require_value_layout(et, span, ctx.report) { self.types.error }
                else if *checked && et != self.types.void && et != self.types.error {
                    self.checked_opt(et, span, ctx.report)
                } else { et }
            }
            Expr::Slice { base, start, end } => {
                let bt = self.check_expr(arena, ctx, *base, None);
                let vb = self.vec_buf_elem(bt);
                if vb.is_none() && matches!(self.types.get(bt), Ty::Ptr { .. }) {
                    ctx.used_effects = ctx.used_effects.union(Effects::MEM);
                }
                for b in [start, end].into_iter().flatten() { self.check_bound(arena, ctx, *b, "slice bound"); }
                if self.contains_void(bt) { self.value_error(ctx, span) }
                else if bt == self.types.str_ { self.types.str_ }
                else if let Some(et) = vb.map(|x| x.2).or_else(|| self.types.elem_ty(bt)) {
                    if !self.require_value_layout(et, span, ctx.report) { self.types.error }
                    else if exp_in == Some(self.types.str_) && et == self.types.u8_ { self.types.str_ } else {
                        // A read-only binding can still point to a mutable Vec or Buf.
                        let readonly = matches!(self.types.get(bt),
                            Ty::Slice { is_const: true, .. } | Ty::Ptr { is_const: true, .. })
                            || exp_in.is_some_and(|t| matches!(self.types.get(t), Ty::Slice { is_const: true, .. }));
                        let mutable_view = vb.is_some()
                            && matches!(self.types.get(bt), Ty::Ptr { is_const: false, .. });
                        let (is_c, packed) = self.place_qualifiers(arena, ctx, *base);
                        if ctx.report && matches!(self.types.get(bt), Ty::Array { .. })
                            && (self.packed_arr_exprs.contains(base) || packed && self.types.layout(et).align > 1) {
                            self.diags.error("E116", span, "cannot slice unaligned packed struct field");
                        }
                        let frozen = !readonly && !mutable_view && (self.const_arr_exprs.contains(base) || is_c);
                        if frozen && exp_in.is_some() && ctx.report && !ctx.in_trust && !ctx.declares_mem {
                            self.emit_e114(id, span,
                                "cannot slice immutable 'const' storage into mutable slice".into());
                        }
                        self.types.slice(readonly || frozen && exp_in.is_none(), et)
                    }
                } else {
                    if ctx.report && bt != self.types.error {
                        self.diags.error("E116", span,
                            format!("cannot slice value of type '{}'", self.types.display(bt)));
                    }
                    self.types.error
                }
            }
            Expr::Cast { ty, inner } => {
                let tt = self.resolve_type_ctx(arena, ctx, ty, span);
                if ctx.report && !ctx.in_probe && self.types.is_slice_like(self.types.unwrap_opts(tt)) {
                    ctx.call_casts.push((id, *inner, tt));
                }
                self.check_cast(arena, ctx, *inner, tt, span)
            }
            Expr::StructLit { ty, fields } =>
                self.check_struct_lit(arena, ctx, ty.as_ref(), fields, (expected, mode), id),
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } => {
                let p = IfParts { cond_bind, cond: *cond, then_body, elifs, else_body };
                let r = self.check_if(arena, ctx, &p, expected, None);
                let fl = self.block_arr_flags(arena, then_body) | self.block_arr_flags(arena, else_body)
                    | elifs.iter().fold(0, |a, (_, _, b)| a | self.block_arr_flags(arena, b));
                if fl & 1 != 0 { self.const_arr_exprs.insert(id); }
                if fl & 2 != 0 { self.packed_arr_exprs.insert(id); }
                r
            }
            Expr::MatchExpr { scrut, arms } => {
                let r = self.check_match(arena, ctx, *scrut, arms, expected, true);
                let fl = arms.iter().fold(0, |a, arm| a | self.block_arr_flags(arena, &arm.body));
                if fl & 1 != 0 { self.const_arr_exprs.insert(id); }
                if fl & 2 != 0 { self.packed_arr_exprs.insert(id); }
                r
            }
            Expr::Trust { is_arena, body } => {
                let r = self.check_trust_block(arena, ctx, *is_arena, body, expected);
                let fl = self.block_arr_flags(arena, body);
                if fl & 1 != 0 { self.const_arr_exprs.insert(id); }
                if fl & 2 != 0 { self.packed_arr_exprs.insert(id); }
                r
            }
            Expr::Try(inner) => {
                let usage = ResultUse::Propagate(&result);
                let it = self.check_operand(arena, ctx, *inner, expected, MODE_ALLOW_ERR | disc | value_mode, usage);
                let fallible = self.expr_has_err[inner.0 as usize];
                if ctx.in_defer && ctx.report && (fallible || self.types.is_opt(it)) {
                    let msg = if fallible { "'?' cannot exit a 'defer' block" }
                        else {
                            "optional '?' cannot return 'none' from a 'defer' block (use '??' for a local fallback)"
                        };
                    self.diags.error("E116", span, msg);
                }
                if fallible && let Some(errs) = self.expr_err.get(inner).cloned() {
                    self.propagate_errors(ctx, &errs, span);
                    it
                } else if self.types.is_opt(it) { self.check_opt_try(ctx, id, it, span) }
                else { it }
            }
            Expr::Catch { inner, arms, propagate } => {
                let it = self.check_expr_inner(arena, ctx, *inner, expected,
                    MODE_ALLOW_ERR | MODE_CAUGHT | disc | value_mode);
                let binding = ctx.bound_catch == Some(id) && self.expr_has_err[inner.0 as usize];
                let mut lifted = None;
                let mut rem = self.expr_err.get(inner).cloned().unwrap_or_default();
                let mut unknown = self.expr_has_err[inner.0 as usize] && rem.is_empty();
                let it_slice = self.types.is_slice_like(self.types.unwrap_opts(it));
                let mut fl = u8::from(self.const_arr_exprs.contains(inner))
                    | (u8::from(self.packed_arr_exprs.contains(inner)) << 1);
                for (ai, arm) in arms.iter().enumerate() {
                    let bind_ty = self.catch_ty(arm, &rem, *inner, &arms[..ai], span, ctx.report);
                    if !arm.is_payload { self.discard_errors(arena, ctx, &rem, Some((ai, arm)), id); }
                    else if ctx.report { self.drops.implicit.catch_types.insert((id, ai), bind_ty); }
                    if arm.tags.is_empty() { rem.clear(); unknown = false; }
                    for tag in &arm.tags { self.register_tag_checked(tag, span, ctx.report); rem.remove(tag); }
                    ctx.push_scope();
                    if let Some(b) = &arm.bind { ctx.define(b, bind_ty); }
                    let prev_tag = ctx.catch_tag.take();
                    if arm.tags.len() == 1 && arm.bind.is_none() { ctx.catch_tag = Some(arm.tags[0].clone()); }
                    let skip = binding && self.catch_none_tail(arena, &arm.body, it);
                    let target = if skip { self.types.opt(it) } else { it };
                    let at = self.check_block(arena, ctx, &arm.body,
                        (disc == 0 && it != self.types.void).then_some(target));
                    ctx.catch_tag = prev_tag;
                    ctx.pop_scope();
                    let af = self.block_arr_flags(arena, &arm.body);
                    fl |= if it_slice { af & !2 } else { af };
                    // Only a reachable none lifts the result. Calls in the arm are resolved now.
                    if skip {
                        if !self.stmts_diverge(arena, &arm.body) { lifted = Some(target); }
                    } else if ctx.report && disc == 0 && it != self.types.void
                        && it != self.types.error && !self.stmts_diverge(arena, &arm.body) {
                        let aspan = arm.body.last().map_or(span, |s| arena.get_stmt(*s).1);
                        if at == self.types.void {
                            let void_try = !ctx.in_defer && self.catch_propagates_void(arena, &arm.body);
                            self.emit_missing_catch_value(aspan, it, void_try);
                        } else {
                            self.check_catch_tail(arena, ctx, &arm.body, *inner, (at, it), aspan);
                        }
                    }
                }
                if fl & 1 != 0 { self.const_arr_exprs.insert(id); }
                if fl & 2 != 0 { self.packed_arr_exprs.insert(id); }
                let it = lifted.map_or(it, |ty| self.checked_inline(ty, span, ctx.report));
                if *propagate && (unknown || !rem.is_empty()) && ctx.in_defer && ctx.report {
                    self.diags.error("E116", span, "'?' cannot exit a 'defer' block");
                }
                if *propagate {
                    self.propagate_errors(ctx, &rem, span);
                } else if unknown || !rem.is_empty() {
                    self.set_expr_err(id, rem);
                }
                it
            }
            Expr::Coalesce { lhs, rhs } => {
                let fallback = (mode & MODE_CAUGHT) | if float { MODE_FLOAT } else { MODE_VAL };
                let ty = self.check_coalesce(arena, ctx, id, (*lhs, *rhs), expected,
                    (fallback, value_mode, result));
                self.closure_store(arena, ctx, *rhs, ty);
                ty
            }
            Expr::AddrOf(inner) => {
                let it = self.check_expr(arena, ctx, *inner, None);
                self.retire_local_fn(arena, ctx, *inner);
                self.closure_store(arena, ctx, *inner, it);
                if ctx.report && self.is_private_atomic_global_place(arena, ctx, *inner) {
                    self.diags.error("E114", span,
                        "cannot take address of a private sync.Atomic global, call atomic methods directly");
                }
                let (is_c, packed) = self.place_qualifiers(arena, ctx, *inner);
                if !is_c { self.check_std_field_write(arena, ctx, *inner); }
                if packed && it != NO_TY && self.types.layout(it).align > 1 {
                    ctx.used_effects = ctx.used_effects.union(Effects::MEM);
                }
                if self.contains_void(it) { self.value_error(ctx, span) } else { self.types.ptr(is_c, it) }
            }
            Expr::Deref(inner) => {
                let it = self.check_expr(arena, ctx, *inner, None);
                if let Ty::Ptr { inner: pt, .. } = *self.types.get(it) {
                    if self.require_value_layout(pt, span, ctx.report) { pt } else { self.types.error }
                } else {
                    if ctx.report && it != self.types.error {
                        let (kind, hint) = if let Some(ptr) = self.types.unwrap_opt(it)
                            && let Ty::Ptr { inner, .. } = *self.types.get(ptr)
                            && inner != self.types.void && !self.unresolved_named_arg(inner)
                            && self.require_value_layout(inner, span, false)
                        {
                            ("optional pointer", ". Bind it with 'if p = opt:' before using '*p'")
                        } else { ("non-pointer type", "") };
                        self.diags.error("E116", span,
                            format!("cannot dereference {kind} '{}'{hint}", self.types.display(it)));
                    }
                    self.failed_projection(ctx, it)
                }
            }
            Expr::GenericRef { base, type_args } => self.resolve_generic_ref(arena, ctx, id, *base, type_args)
                .map_or(self.types.error, |fid| self.fn_value(ctx, id, fid, exp_in, span)),
            Expr::Lambda { params, body, move_captures } => {
                let ty = if *move_captures { self.check_owned_lambda(arena, ctx, id, params, body, exp_in) }
                    else { self.check_lambda(arena, ctx, id, params, body, expected) };
                // OwnedFn conversion checks the inferred errors before the body reports diagnostics.
                if !ctx.in_probe && (ctx.report || *move_captures) {
                    self.remember_callback_error_type(id, ty, exp_in);
                }
                ty
            }
        };
        let ty = self.erase_value(arena, ctx, id, ty, exp_in, mode);
        if block && matches!(self.types.get(ty), Ty::Closure { .. }) { self.closure_value(arena, ctx, id); }
        if block { (ctx.in_inf_ret_tail, ctx.discard_tail, ctx.tail_mode) = saved_tail; }
        if block && ctx.report && disc == 0 && self.diags.items.len() == before {
            self.check_value_block(arena, id, ty);
        }
        self.expr_ty[id.0 as usize] = ty;
        if let Ty::Array { inner, .. } = *self.types.get(ty) {
            let (is_c, packed) = self.place_qualifiers(arena, ctx, id);
            if is_c { self.const_arr_exprs.insert(id); }
            if packed && self.types.layout(inner).align > 1 { self.packed_arr_exprs.insert(id); }
        }
        if mode & (MODE_ALLOW_ERR | MODE_DISCARD) == MODE_DISCARD && self.expr_has_err[id.0 as usize]
            && let Some(errs) = self.expr_err.get(&id).cloned()
        {
            self.discard_errors(arena, ctx, &errs, None, id);
        }
        if ctx.report && mode & (MODE_ALLOW_ERR | MODE_DISCARD) == 0 && self.expr_has_err[id.0 as usize]
        { self.emit_e112(e, span, id, ctx, mode & MODE_CAUGHT != 0); }
        ty
    }
}
