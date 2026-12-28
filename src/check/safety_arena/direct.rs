use super::*;

impl Checker<'_> {
    pub(in crate::check) fn direct_mask_ext(
        &self,
        arena: &Arena,
        id: ExprId,
        fl: &FlowCtx<'_>,
        wrap: bool,
        d: u32,
    ) -> u64 {
        if d > 64 {
            return 0;
        }
        match arena.get_expr(id).0 {
            Expr::Cast { inner: x, .. } | Expr::AddrOf(x) | Expr::Try(x) => {
                self.direct_mask_ext(arena, *x, fl, wrap, d + 1)
            }
            Expr::Field { base, .. } if wrap && self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) => {
                self.direct_mask_ext(arena, *base, fl, true, d + 1)
            }
            Expr::Index { base: x, .. } if wrap || self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) => {
                self.direct_mask_ext(arena, *x, fl, true, d + 1)
            }
            Expr::Ident(_) => match self.expr_res.get(&id) {
                Some(ExprRes::SelfField(..)) if wrap && self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) => 1,
                Some(ExprRes::Local(n) | ExprRes::WithField(n, ..)) => {
                    let dm = fl.direct.get(n).copied().unwrap_or(0);
                    if wrap { dm | fl.env.get(n).map_or(0, |v| v.0) } else { dm }
                }
                Some(ExprRes::Capture(ci, _)) => {
                    if fl.in_lambda {
                        let dm = fl.cap_dir.get(*ci).copied().unwrap_or(0);
                        if wrap { dm | fl.cap_env.get(*ci).map_or(0, |v| v.0) } else { dm }
                    } else {
                        2
                    }
                }
                _ => 0,
            },
            Expr::Coalesce { lhs, rhs } => {
                self.direct_mask_ext(arena, *lhs, fl, wrap, d + 1) | self.direct_mask_ext(arena, *rhs, fl, wrap, d + 1)
            }
            Expr::StructLit { fields, .. } if wrap => {
                fields.iter().fold(0, |a, f| a | self.direct_mask_ext(arena, f.value, fl, true, d + 1))
            }
            Expr::ArrayLit(es) if wrap => {
                es.iter().fold(0, |a, &e| a | self.direct_mask_ext(arena, e, fl, true, d + 1))
            }
            Expr::Trust { body, .. } => self.tail_direct_mask(arena, body, fl, wrap, d + 1),
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                let mut m = self.tail_direct_mask(arena, then_body, fl, wrap, d + 1)
                    | self.tail_direct_mask(arena, else_body, fl, wrap, d + 1);
                for (_, _, b) in elifs {
                    m |= self.tail_direct_mask(arena, b, fl, wrap, d + 1);
                }
                m
            }
            Expr::MatchExpr { arms, .. } => {
                arms.iter().fold(0, |a, ar| a | self.tail_direct_mask(arena, &ar.body, fl, wrap, d + 1))
            }
            Expr::Catch { inner, arms, .. } => {
                arms.iter().fold(self.direct_mask_ext(arena, *inner, fl, wrap, d + 1), |a, ar| {
                    a | self.tail_direct_mask(arena, &ar.body, fl, wrap, d + 1)
                })
            }
            Expr::Call { callee, args, .. } => match self.expr_res.get(&id) {
                Some(ExprRes::EnumConstruct(..)) if wrap => {
                    args.iter().fold(0, |a, x| a | self.direct_mask_ext(arena, x.value, fl, true, d + 1))
                }
                Some(ExprRes::Builtin(b)) if b.is_load() || matches!(b, Builtin::Cast(_)) => {
                    args.first().map_or(0, |a| self.direct_mask_ext(arena, a.value, fl, wrap, d + 1))
                }
                Some(ExprRes::Fn(func)) if wrap || self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) => {
                    self.call_direct_mask(arena, id, None, *func, args, fl, wrap, d + 1)
                }
                Some(ExprRes::MethodCall { recv, func }) if wrap || self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) => {
                    self.call_direct_mask(arena, id, Some(*recv), *func, args, fl, wrap, d + 1)
                }
                _ if wrap || self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) => self
                    .known_fn(*callee, args.len())
                    .map_or(0, |f| self.call_direct_mask(arena, id, None, f, args, fl, wrap, d + 1)),
                _ => 0,
            },
            _ => 0,
        }
    }

    fn tail_direct_mask(&self, arena: &Arena, body: &[StmtId], fl: &FlowCtx<'_>, wrap: bool, d: u32) -> u64 {
        let Some(&last) = body.last() else { return 0 };
        let Stmt::Expr(e) = arena.get_stmt(last).0 else { return 0 };
        if let Some((masks, _)) = fl.rb.tails.borrow().get(e) {
            return masks[usize::from(wrap)];
        }
        self.direct_mask_ext(arena, *e, fl, wrap, d)
    }

    #[allow(clippy::too_many_arguments)]
    fn call_direct_mask(
        &self,
        arena: &Arena,
        id: ExprId,
        recv: Option<ExprId>,
        func: FnId,
        args: &[CallArg],
        fl: &FlowCtx<'_>,
        wrap: bool,
        d: u32,
    ) -> u64 {
        let fm = fl.rb.return_mask(func.0 as usize);
        let mut m = if fm & 1 != 0 { recv.map_or(0, |r| self.direct_mask_ext(arena, r, fl, wrap, d)) } else { 0 };
        for (ai, a) in args.iter().enumerate() {
            let pi = self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            if pi < 63 && fm & (1u64 << (pi + 1)) != 0 {
                m |= self.direct_mask_ext(arena, a.value, fl, wrap, d);
            }
        }
        m
    }

    pub(in crate::check) fn close_receiver(
        &self,
        arena: &Arena,
        call: ExprId,
        mut r: ExprId,
        fl: &mut FlowCtx<'_>,
        mut wrap: bool,
    ) {
        // Dropping an element through a computed address leaves its container live.
        if !wrap && matches!(self.expr_res.get(&call), Some(ExprRes::Builtin(Builtin::DropVal(_)))) {
            let field =
                matches!(arena.get_expr(r).0, Expr::Ident(_) | Expr::Field { .. }) && self.field_pointer(arena, r, fl);
            if !field && !self.is_inline_drop_target(arena, r, &fl.direct) {
                return;
            }
        }
        let is_ptr = |id| self.is_ty(id, |t| matches!(t, Ty::Ptr { .. }));
        if let Expr::Deref(p) = *arena.get_expr(r).0
            && !is_ptr(r)
        {
            r = p;
        }
        // A pointer argument can name the owner itself. A pointer field selects another owner.
        wrap |= self.field_pointer(arena, r, fl);
        let mut root = r;
        while let Expr::Field { base, .. } = arena.get_expr(root).0 {
            wrap |= is_ptr(root);
            root = *base;
        }
        let via_root = wrap || is_ptr(root) || matches!(self.expr_res.get(&root), Some(ExprRes::WithField(..)));
        let dm = self.direct_mask_ext(arena, if via_root { root } else { r }, fl, wrap, 0);
        fl.close |= dm;
        if wrap {
            fl.close_p |= dm;
        }
    }

    /// Does this drop target a parameter or an inline field of a parameter or receiver?
    pub(in crate::check) fn is_inline_drop_target(
        &self,
        arena: &Arena,
        id: ExprId,
        direct: &FxMap<String, u64>,
    ) -> bool {
        let id = peel_casts(arena, id);
        match arena.get_expr(id).0 {
            Expr::Ident(n) if matches!(self.expr_res.get(&id), Some(ExprRes::Local(_))) => direct.contains_key(n),
            Expr::AddrOf(inner) => {
                let mut cur = *inner;
                loop {
                    if matches!(self.expr_res.get(&cur), Some(ExprRes::SelfField(..))) {
                        return cur == *inner || !self.is_ty(cur, |t| matches!(t, Ty::Ptr { .. }));
                    }
                    match arena.get_expr(cur).0 {
                        Expr::Ident(n) if matches!(self.expr_res.get(&cur), Some(ExprRes::Local(_))) => {
                            return direct.contains_key(n);
                        }
                        Expr::Field { base, .. } => {
                            if cur != *inner && self.is_ty(cur, |t| matches!(t, Ty::Ptr { .. })) {
                                return false;
                            }
                            cur = *base;
                        }
                        _ => return false,
                    }
                }
            }
            _ => false,
        }
    }
}
