use super::*;

impl Checker<'_> {
    pub(super) fn scan_expr_stack(&self, arena: &Arena, id: ExprId, out: &mut FnInfo) {
        let (e, span) = arena.get_expr(id);
        out.callees
            .extend(self.drops.implicit.discards(id).iter().map(|s| s.1));
        if matches!(self.expr_res.get(&id), Some(ExprRes::ConstStr(_))) {
            out.cur = align_up(out.cur, 8).saturating_add(16);
            return;
        }
        match e {
            Expr::AddrOf(inner) => {
                let mut cur = *inner;
                loop {
                    match arena.get_expr(cur).0 {
                        Expr::Ident(n)
                            if matches!(self.expr_res.get(&cur), Some(ExprRes::Local(_))) =>
                        {
                            out.addr_taken.insert(n.clone());
                            break;
                        }
                        Expr::Field { base, .. } | Expr::Index { base, .. } => cur = *base,
                        _ => break,
                    }
                }
                self.scan_expr_stack(arena, *inner, out);
            }
            Expr::Call { callee, args, .. } => {
                let res = self.expr_res.get(&id);
                match res {
                    Some(ExprRes::Builtin(Builtin::DropVal(Some(f)))) => out.add_callee(*f),
                    Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) => {
                        out.add_callee(*f);
                        for ty in self.fns[f.0 as usize].errs.payload_types() {
                            self.add_stack_slot(&mut out.cur, ty);
                        }
                        self.scan_default_args_stack(arena, id, *f, args, out);
                    }
                    Some(ExprRes::PushFStr {
                        buf_sid,
                        buf_new,
                        push_buf,
                        close_fn,
                        parts,
                        need_alias_check,
                        ..
                    }) => {
                        for &f in parts {
                            out.add_callee(f);
                        }
                        if *need_alias_check {
                            for f in [*buf_new, *push_buf, *close_fn] {
                                out.add_callee(f);
                            }
                            let bl = self.types.structs[buf_sid.0 as usize].layout;
                            out.cur = align_up(out.cur, bl.align.max(1)).saturating_add(bl.size);
                            out.cur = align_up(out.cur, 8).saturating_add(8);
                        }
                    }
                    Some(ExprRes::IfaceCall { .. }) => {
                        out.indirect.get_or_insert(span);
                    }
                    Some(ExprRes::EnumConstruct(..)) => self.add_nonscalar_expr(id, &mut out.cur),
                    Some(ExprRes::Builtin(Builtin::Rt(RuntimeFn::ThreadSpawn))) => {
                        if let Some(ExprRes::FnVal(f)) =
                            args.first().and_then(|a| self.expr_res.get(&a.value))
                        {
                            out.workers.push(*f);
                        } else {
                            out.indirect.get_or_insert(span);
                        }
                    }
                    Some(
                        ExprRes::Builtin(_)
                        | ExprRes::ExternFn(_)
                        | ExprRes::TypeSize(_)
                        | ExprRes::TypeAlign(_),
                    ) => {}
                    _ => {
                        if self.expr_ty[callee.0 as usize] != NO_TY
                            && matches!(
                                self.types.get(self.expr_ty[callee.0 as usize]),
                                Ty::FnPtr { .. } | Ty::Closure { .. }
                            )
                        {
                            out.indirect.get_or_insert(span);
                        }
                    }
                }
                let rt = self.expr_ty[id.0 as usize];
                if !matches!(
                    res,
                    Some(ExprRes::EnumConstruct(..) | ExprRes::TypeSize(_) | ExprRes::TypeAlign(_))
                ) && rt != NO_TY
                    && rt != self.types.void
                    && !self.types.is_scalar(rt)
                {
                    self.add_stack_slot(&mut out.cur, rt);
                }
                if !matches!(arena.get_expr(*callee).0, Expr::Ident(_)) {
                    self.scan_expr_stack(arena, *callee, out);
                }
                self.scan_call_arg_coercions(id, *callee, res, args, &mut out.cur);
                for a in args {
                    self.scan_expr_stack(arena, a.value, out);
                }
            }
            Expr::IfExpr {
                cond_bind,
                cond,
                then_body,
                elifs,
                else_body,
            } => {
                self.add_nonscalar_expr(id, &mut out.cur);
                self.scan_if_stack(
                    arena,
                    cond_bind.as_deref(),
                    StmtId(u32::MAX),
                    *cond,
                    then_body,
                    elifs,
                    else_body,
                    out,
                );
            }
            Expr::MatchExpr { scrut, arms } => {
                self.add_nonscalar_expr(id, &mut out.cur);
                self.scan_match_stack(arena, *scrut, arms, out);
            }
            Expr::Catch { inner, arms, .. } => {
                self.add_nonscalar_expr(id, &mut out.cur);
                self.scan_expr_stack(arena, *inner, out);
                for (ai, a) in arms.iter().enumerate() {
                    let payload = self.drops.implicit.catch_types.get(&(id, ai));
                    if let Some(&ty) = payload {
                        self.add_stack_slot(&mut out.cur, ty);
                    }
                    self.scan_block_stack(arena, &a.body, out);
                }
            }
            Expr::Trust { body, .. } => {
                self.add_nonscalar_expr(id, &mut out.cur);
                self.scan_block_stack(arena, body, out);
            }
            Expr::Unary { inner: x, .. }
            | Expr::Deref(x)
            | Expr::Cast { inner: x, .. }
            | Expr::Try(x)
            | Expr::Field { base: x, .. } => self.scan_expr_stack(arena, *x, out),
            Expr::None => self.add_nonscalar_expr(id, &mut out.cur),
            Expr::Coalesce { lhs, rhs } => {
                self.add_nonscalar_expr(id, &mut out.cur);
                self.add_opt_coerce(
                    &mut out.cur,
                    self.expr_ty[rhs.0 as usize],
                    self.expr_ty[id.0 as usize],
                );
                self.scan_expr_stack(arena, *lhs, out);
                self.scan_expr_stack(arena, *rhs, out);
            }
            Expr::Binary { lhs, rhs, .. }
            | Expr::Index {
                base: lhs,
                idx: rhs,
                ..
            } => {
                self.scan_expr_stack(arena, *lhs, out);
                self.scan_expr_stack(arena, *rhs, out);
            }
            Expr::Str(_) => {
                out.cur = align_up(out.cur, 8).saturating_add(16);
            }
            Expr::FStr(ps) => {
                let stack_buf = matches!(
                    self.expr_res.get(&id),
                    Some(ExprRes::FStr {
                        mode: FStrMode::ViewStack,
                        ..
                    })
                );
                if stack_buf {
                    out.cur = align_up(out.cur, 16).saturating_add(288);
                } else {
                    let et = self.expr_ty[id.0 as usize];
                    if et != NO_TY {
                        self.add_stack_slot(&mut out.cur, et);
                    }
                }
                if let Some(ExprRes::FStr {
                    buf_new,
                    parts,
                    close_fn,
                    ..
                }) = self.expr_res.get(&id)
                {
                    if !stack_buf {
                        out.callees.push(*buf_new);
                    }
                    out.callees.extend(close_fn);
                    for &f in parts {
                        out.callees.push(f);
                    }
                }
                for p in ps {
                    if let FPart::Expr(x, _) = p {
                        self.scan_expr_stack(arena, *x, out);
                    }
                }
            }
            Expr::Slice { base, start, end } => {
                out.cur = align_up(out.cur, 8).saturating_add(16);
                self.scan_expr_stack(arena, *base, out);
                for x in [*start, *end].into_iter().flatten() {
                    self.scan_expr_stack(arena, x, out);
                }
            }
            Expr::ArrayLit(es) => {
                let et = self.expr_ty[id.0 as usize];
                if et != NO_TY && !self.types.is_scalar(et) {
                    self.add_stack_slot(&mut out.cur, et);
                }
                let inn = if et != NO_TY
                    && let Ty::Array { inner, .. } | Ty::Slice { inner, .. } = *self.types.get(et)
                {
                    inner
                } else {
                    NO_TY
                };
                for &x in es {
                    self.scan_coerced_expr(arena, x, inn, out);
                }
            }
            Expr::ChainedCmp { vals: es, .. } => {
                for &x in es {
                    self.scan_expr_stack(arena, x, out);
                }
            }
            Expr::StructLit { fields, .. } => {
                let et = self.expr_ty[id.0 as usize];
                if et != NO_TY && !self.types.is_scalar(et) {
                    self.add_stack_slot(&mut out.cur, et);
                }
                let sid_o = (et != NO_TY)
                    .then(|| {
                        if let Ty::Struct(s) = *self.types.get(et) {
                            Some(s)
                        } else {
                            None
                        }
                    })
                    .flatten();
                for (fi, f) in fields.iter().enumerate() {
                    if let Some(s) = sid_o {
                        let si = &self.types.structs[s.0 as usize];
                        let k = f
                            .name
                            .as_ref()
                            .and_then(|n| si.field_index(n))
                            .unwrap_or(fi);
                        if let Some(fd) = si.fields.get(k) {
                            self.add_opt_coerce(
                                &mut out.cur,
                                self.expr_ty[f.value.0 as usize],
                                fd.ty,
                            );
                        }
                    }
                    self.scan_expr_stack(arena, f.value, out);
                }
            }
            Expr::Lambda { .. } => {
                if let Some(ExprRes::Closure { captures, .. }) = self.expr_res.get(&id) {
                    out.cur = align_up(out.cur, 8).saturating_add(16 + (captures.len() as u64) * 8);
                }
            }
            Expr::InList { val, items } => {
                self.scan_expr_stack(arena, *val, out);
                for &x in items {
                    self.scan_expr_stack(arena, x, out);
                }
            }
            _ => {}
        }
    }

    fn scan_call_arg_coercions(
        &self,
        id: ExprId,
        callee: ExprId,
        res: Option<&ExprRes>,
        args: &[CallArg],
        cur: &mut u64,
    ) {
        let ord = self.call_arg_order.get(&id);
        for (ai, a) in args.iter().enumerate() {
            let pi = ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let pt = match res {
                Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) => {
                    self.fns[f.0 as usize].params.get(pi).map(|p| p.1)
                }
                Some(ExprRes::IfaceCall { iface, method, .. }) => {
                    self.types.ifaces[iface.0 as usize].methods[*method]
                        .params
                        .get(pi)
                        .map(|p| p.1)
                }
                Some(ExprRes::ExternFn(e)) => {
                    self.externs[e.0 as usize].params.get(pi).map(|p| p.1)
                }
                Some(ExprRes::EnumConstruct(eid, vi)) => self.types.enums[eid.0 as usize].variants
                    [*vi as usize]
                    .fields
                    .get(pi)
                    .map(|p| p.1),
                Some(ExprRes::Builtin(_) | ExprRes::PushFStr { .. }) => None,
                _ => {
                    let ct = self.expr_ty[callee.0 as usize];
                    if ct != NO_TY
                        && let Ty::FnPtr { params, .. } | Ty::Closure { params, .. } =
                            self.types.get(ct)
                    {
                        params.get(pi).copied()
                    } else {
                        None
                    }
                }
            };
            if let Some(p) = pt {
                self.add_opt_coerce(cur, self.expr_ty[a.value.0 as usize], p);
            }
        }
    }

    #[inline]
    fn add_nonscalar_expr(&self, id: ExprId, cur: &mut u64) {
        let et = self.expr_ty[id.0 as usize];
        if et != NO_TY && et != self.types.void && !self.types.is_scalar(et) {
            self.add_stack_slot(cur, et);
        }
    }

    fn scan_default_args_stack(
        &self,
        arena: &Arena,
        id: ExprId,
        f: FnId,
        args: &[CallArg],
        out: &mut FnInfo,
    ) {
        let sig = &self.fns[f.0 as usize];
        if sig.defaults.is_empty() || args.len() >= sig.params.len() {
            return;
        }
        let ord = self.call_arg_order.get(&id);
        for (pi, (_, pt, _)) in sig.params.iter().enumerate() {
            let provided = match ord {
                Some(o) => o.contains(&pi),
                None => pi < args.len(),
            };
            if !provided && let Some(def) = sig.default_of(pi) {
                self.scan_coerced_expr(arena, def, *pt, out);
            }
        }
    }
}
