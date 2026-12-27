use super::*;

// Even an incomplete branch can contribute pointer origins. Visit every arm.
pub(super) fn branches(
    then_body: &[StmtId], elifs: &[(Option<String>, ExprId, Vec<StmtId>)], else_body: &[StmtId],
    mut visit: impl FnMut(&[StmtId]) -> bool,
) -> bool {
    let mut ok = visit(then_body) & visit(else_body);
    for (_, _, body) in elifs { ok &= visit(body); }
    ok
}

impl Checker<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn pointer_tail(&self, arena: &Arena, body: &[StmtId], sum: &SafetySummaries, sc: &SCtx,
        st: &State, call: Option<(ExprId, FnId)>, off: usize, out: &mut Vec<Place>) -> bool {
        if call.is_some() && body.len() != 1 { return false; }
        let Some(&s) = body.last() else { return false };
        match arena.get_stmt(s).0 {
            Stmt::Expr(e) | Stmt::Return(Some(e)) => self.pointer_inputs(arena, *e, sum, sc, st, call, off, out),
            Stmt::If { then_body, elifs, else_body, .. } => branches(then_body, elifs, else_body, |body| {
                self.pointer_tail(arena, body, sum, sc, st, call, off, out)
            }),
            _ => false,
        }
    }

    // A getter may return the address of an inline field or a pointer held in one.
    #[allow(clippy::too_many_arguments)]
    fn getter(&self, arena: &Arena, call: ExprId, f: FnId, value: ExprId, sum: &SafetySummaries,
        sc: &SCtx, st: &State, out: &mut Vec<Place>) -> bool {
        let (take, field) = match arena.get_expr(value).0 {
            Expr::AddrOf(v) => (true, *v),
            _ => (false, value),
        };
        if !matches!(self.expr_res.get(&field), Some(ExprRes::FieldAccess(..))) { return false; }
        let (base, off) = self.pointer_path(arena, field);
        let Some(ExprRes::Local(name)) = self.expr_res.get(&base) else { return false };
        let Some(arg) = self.actual(arena, call, f, name) else { return false };
        let ptr = self.is_ty(base, |t| matches!(t, Ty::Ptr { .. }));
        if take && !ptr { return false; }
        let mut input = Vec::new();
        self.pointer_inputs(arena, arg, sum, sc, st, None, if ptr { ADDRESS } else { 0 }, &mut input);
        for (root, k, via) in input {
            if take {
                let pos = k - ADDRESS + off;
                out.push((root, ADDRESS + pos, self.projection(arena, field, base, pos, via)));
            } else if ptr {
                for &(src, key, owner, ref origin) in &st.pointers {
                    if src == root && key == k - ADDRESS + off {
                        out.push((owner, ADDRESS + origin.as_ref().map_or(0, |p| p.off), origin.clone()));
                    }
                }
            } else if k == off {
                out.push((root, ADDRESS + via.as_ref().map_or(0, |p| p.off), via));
            }
        }
        true
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn pointer_call_inputs(&self, arena: &Arena, id: ExprId, args: &[CallArg],
        sum: &SafetySummaries, sc: &SCtx, st: &State, off: usize, out: &mut Vec<Place>) -> bool {
        let Some(res) = self.expr_res.get(&id) else { return false };
        let (ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) = res else { return false };
        let fm = sum.fn_ret_borrows[f.0 as usize];
        if fm == 0 && args.len() < 64 { return true; }
        // Resolve direct factory returns by parameter before falling back to the borrow mask.
        let mut refs = Vec::new();
        if matches!(res, ExprRes::Fn(_)) {
            if off >= ADDRESS && let Some(v) = self.getter_result(arena, *f)
                && self.getter(arena, id, *f, v, sum, sc, st, out) { return true; }
            if self.single_body(arena, *f).is_some() {
                let body = &self.fn_bodies[f.0 as usize].4;
                if self.pointer_tail(arena, body, sum, sc, st, Some((id, *f)), off, &mut refs) {
                    self.resolve_inputs(arena, sum, sc, st, &refs, out);
                    return true;
                }
                refs.clear();
            }
        }
        let ty = self.expr_ty[id.0 as usize];
        let order = self.call_arg_order.get(&id);
        for (i, arg) in args.iter().enumerate() {
            let pi = order.and_then(|o| o.get(i).copied()).unwrap_or(i);
            if pi < 63 && fm & (1 << (pi + 1)) == 0 { continue; }
            let at = self.expr_ty[arg.value.0 as usize];
            if ty == at {
                refs.push((arg.value.0, off, None));
            } else if let Ty::Struct(sid) = self.types.get(ty)
                && self.is_ty(arg.value, |t| matches!(t, Ty::Ptr { .. }))
            {
                for field in &self.types.structs[sid.0 as usize].fields {
                    if field.ty == at { refs.push((arg.value.0, off + field.offset as usize, None)); }
                }
            }
        }
        self.resolve_inputs(arena, sum, sc, st, &refs, out);
        true
    }

    // A factory may repeat an argument in many fields or branches. Evaluate its expression once.
    pub(super) fn resolve_inputs(&self, arena: &Arena, sum: &SafetySummaries, sc: &SCtx, st: &State,
        refs: &[Place], out: &mut Vec<Place>) {
        for (i, &(arg, off, _)) in refs.iter().enumerate() {
            if refs[..i].iter().any(|p| p.0 == arg) { continue; }
            if off >= ADDRESS {
                self.pointer_inputs(arena, ExprId(arg), sum, sc, st, None, off, out);
                continue;
            }
            let start = out.len();
            self.pointer_inputs(arena, ExprId(arg), sum, sc, st, None, 0, out);
            for j in start..out.len() {
                let (owner, k, via) = out[j].clone();
                out[j].1 += off;
                for &(other, pos, _) in &refs[i+1..] {
                    if other == arg && pos != off { out.push((owner, pos + k, via.clone())); }
                }
            }
        }
    }
}
