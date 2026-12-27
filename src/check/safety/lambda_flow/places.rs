use super::*;

#[derive(Clone, Copy)]
enum FlowStep {
    Deref,
    Slice,
}

impl Checker<'_> {
    pub(in crate::check) fn place_mask(&self, arena: &Arena, id: ExprId, fl: &FlowCtx<'_>) -> u64 {
        match self.expr_res.get(&id) {
            Some(ExprRes::SelfField(..)) => return 1,
            Some(ExprRes::WithField(wn, ..) | ExprRes::Local(wn)) => return fl.env.get(wn).map_or(0, |v| v.0 | v.1),
            Some(ExprRes::Capture(ci, _)) => {
                return if fl.in_lambda { fl.cap_env.get(*ci).map_or(0, |v| v.0 | v.1) } else { 2 };
            }
            _ => {}
        }
        if let Some(p) = self.projected_pointer(arena, id, fl) {
            return self.place_mask(arena, p, fl);
        }
        match arena.get_expr(id).0 {
            Expr::Field { base, .. }
            | Expr::Index { base, .. }
            | Expr::Deref(base)
            | Expr::Cast { inner: base, .. }
            | Expr::AddrOf(base) => self.place_mask(arena, *base, fl),
            Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } => {
                self.place_mask(arena, *lhs, fl) | self.place_mask(arena, *rhs, fl)
            }
            _ => 0,
        }
    }

    pub(in crate::check) fn with_direct_mask(&self, arena: &Arena, mut id: ExprId, fl: &FlowCtx<'_>) -> u64 {
        while let Expr::Field { base, .. } = *arena.get_expr(id).0 {
            if self.is_ty(base, |t| matches!(t, Ty::Ptr { .. })) {
                id = base;
                break;
            }
            id = base;
        }
        self.direct_mask(arena, id, fl)
    }

    pub(in crate::check) fn is_global_flow(&self, arena: &Arena, mut id: ExprId, fl: &FlowCtx<'_>) -> bool {
        for _ in 0..32 {
            match self.expr_res.get(&id) {
                Some(ExprRes::Global(_)) => return true,
                Some(ExprRes::Capture(ci, _)) => {
                    return fl.in_lambda && fl.cap_glob.get(*ci).copied().unwrap_or(false);
                }
                Some(ExprRes::Local(n) | ExprRes::WithField(n, ..)) => return fl.glob_locals.contains(n),
                _ => {}
            }
            match arena.get_expr(id).0 {
                Expr::Field { base, .. }
                | Expr::Index { base, .. }
                | Expr::Slice { base, .. }
                | Expr::Deref(base)
                | Expr::AddrOf(base)
                | Expr::Try(base)
                | Expr::Cast { inner: base, .. } => id = *base,
                Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } | Expr::Coalesce { lhs, rhs } => {
                    return self.is_global_flow(arena, *lhs, fl) || self.is_global_flow(arena, *rhs, fl);
                }
                Expr::StructLit { fields, .. } => {
                    return fields.iter().any(|f| self.is_global_flow(arena, f.value, fl));
                }
                Expr::ArrayLit(es) => return es.iter().any(|&e| self.is_global_flow(arena, e, fl)),
                Expr::IfExpr { then_body, elifs, else_body, .. } => {
                    return [then_body.as_slice(), else_body.as_slice()]
                        .into_iter()
                        .chain(elifs.iter().map(|(_, _, b)| b.as_slice()))
                        .any(|b| {
                            b.last().is_some_and(
                                |s| matches!(arena.get_stmt(*s).0, Stmt::Expr(e) if self.is_global_flow(arena, *e, fl)),
                            )
                        });
                }
                Expr::MatchExpr { arms, .. } => {
                    return arms.iter().any(|a| {
                        a.body.last().is_some_and(
                            |s| matches!(arena.get_stmt(*s).0, Stmt::Expr(e) if self.is_global_flow(arena, *e, fl)),
                        )
                    });
                }
                Expr::Trust { body, .. } => {
                    return body.last().is_some_and(
                        |s| matches!(arena.get_stmt(*s).0, Stmt::Expr(e) if self.is_global_flow(arena, *e, fl)),
                    );
                }
                Expr::Catch { inner, arms, .. } => {
                    return self.is_global_flow(arena, *inner, fl)
                        || arms.iter().any(|a| {
                            a.body.last().is_some_and(
                                |s| matches!(arena.get_stmt(*s).0, Stmt::Expr(e) if self.is_global_flow(arena, *e, fl)),
                            )
                        });
                }
                Expr::Call { args, .. } => match self.expr_res.get(&id) {
                    Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) => {
                        let fm = fl.rb.return_mask(f.0 as usize) | fl.ra[f.0 as usize];
                        if let Some(ExprRes::MethodCall { recv, .. }) = self.expr_res.get(&id)
                            && fm & 1 != 0
                            && self.is_global_flow(arena, *recv, fl)
                        {
                            return true;
                        }
                        return args.iter().enumerate().any(|(ai, a)| {
                            let pi = self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai);
                            pi < 63 && fm & (1u64 << (pi + 1)) != 0 && self.is_global_flow(arena, a.value, fl)
                        });
                    }
                    Some(ExprRes::EnumConstruct(..)) => {
                        return args.iter().any(|a| self.is_global_flow(arena, a.value, fl));
                    }
                    _ => return false,
                },
                _ => return false,
            }
        }
        false
    }

    pub(super) fn flow_place_locals(&self, arena: &Arena, mut id: ExprId, fl: &FlowCtx<'_>, out: &mut Vec<String>) {
        for _ in 0..32 {
            match self.expr_res.get(&id) {
                Some(ExprRes::Local(n) | ExprRes::WithField(n, ..)) => {
                    if !out.iter().any(|x| x == n) {
                        out.push(n.clone());
                    }
                    return;
                }
                Some(ExprRes::Capture(ci, _)) if fl.in_lambda => {
                    let k = format!("__cap_{ci}");
                    if !out.iter().any(|x| x == &k) {
                        out.push(k);
                    }
                    return;
                }
                _ => {}
            }
            match arena.get_expr(id).0 {
                Expr::Field { base, .. } if self.is_ty(*base, |t| matches!(t, Ty::Ptr { .. })) => {
                    self.collect_flow_refs(arena, *base, fl, out, 0);
                    return;
                }
                Expr::Deref(b) => {
                    self.collect_flow_refs(arena, *b, fl, out, 0);
                    return;
                }
                Expr::Field { base: b, .. }
                | Expr::Index { base: b, .. }
                | Expr::Slice { base: b, .. }
                | Expr::Cast { inner: b, .. }
                | Expr::AddrOf(b)
                | Expr::Try(b) => id = *b,
                _ => {
                    self.collect_flow_refs(arena, id, fl, out, 0);
                    return;
                }
            }
        }
    }

    pub(in crate::check) fn collect_flow_refs(
        &self,
        arena: &Arena,
        id: ExprId,
        fl: &FlowCtx<'_>,
        out: &mut Vec<String>,
        d: u32,
    ) {
        if d > 16 {
            return;
        }
        let push = |out: &mut Vec<String>, n: &str| {
            if !out.iter().any(|x| x == n) {
                out.push(n.to_string());
            }
        };
        match arena.get_expr(id).0 {
            Expr::AddrOf(inner) => self.flow_place_locals(arena, *inner, fl, out),
            Expr::Ident(n) if matches!(self.expr_res.get(&id), Some(ExprRes::Local(_) | ExprRes::WithField(..))) => {
                let key = match self.expr_res.get(&id) {
                    Some(ExprRes::WithField(wn, ..)) => wn.as_str(),
                    _ => n.as_str(),
                };
                if let Some(ps) = fl.pts.get(key) {
                    for p in ps {
                        push(out, p);
                    }
                }
                if self.is_ty(id, |t| matches!(t, Ty::Array { .. })) {
                    push(out, key);
                }
            }
            Expr::Ident(_)
                if fl.in_lambda
                    && let Some(ExprRes::Capture(ci, _)) = self.expr_res.get(&id) =>
            {
                let key = format!("__cap_{ci}");
                if let Some(ps) = fl.pts.get(&key) {
                    for p in ps {
                        push(out, p);
                    }
                }
                if self.is_ty(id, |t| matches!(t, Ty::Array { .. })) {
                    push(out, &key);
                }
            }
            Expr::Slice { base, .. } => {
                if self.is_ty(*base, |t| matches!(t, Ty::Array { .. }))
                    || (self.expr_ty[base.0 as usize] != NO_TY
                        && self.vec_buf_elem(self.expr_ty[base.0 as usize]).is_some())
                {
                    self.flow_place_locals(arena, *base, fl, out);
                }
                self.collect_flow_refs(arena, *base, fl, out, d + 1);
            }
            Expr::Field { base, name } => {
                if name == "ptr" {
                    self.flow_place_locals(arena, *base, fl, out);
                } else {
                    self.collect_flow_refs(arena, *base, fl, out, d + 1);
                }
            }
            Expr::Index { base, .. } | Expr::Cast { inner: base, .. } | Expr::Try(base) => {
                self.collect_flow_refs(arena, *base, fl, out, d + 1)
            }
            Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } | Expr::Coalesce { lhs, rhs } => {
                self.collect_flow_refs(arena, *lhs, fl, out, d + 1);
                self.collect_flow_refs(arena, *rhs, fl, out, d + 1);
            }
            Expr::StructLit { fields, .. } => {
                for f in fields {
                    self.collect_flow_refs(arena, f.value, fl, out, d + 1);
                }
            }
            Expr::ArrayLit(es) => {
                for &e in es {
                    self.collect_flow_refs(arena, e, fl, out, d + 1);
                }
            }
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                for b in [then_body.as_slice(), else_body.as_slice()]
                    .into_iter()
                    .chain(elifs.iter().map(|(_, _, b)| b.as_slice()))
                {
                    if let Some(&s) = b.last()
                        && let Stmt::Expr(e) = arena.get_stmt(s).0
                    {
                        self.collect_flow_refs(arena, *e, fl, out, d + 1);
                    }
                }
            }
            Expr::MatchExpr { arms, .. } => {
                for a in arms {
                    if let Some(&s) = a.body.last()
                        && let Stmt::Expr(e) = arena.get_stmt(s).0
                    {
                        self.collect_flow_refs(arena, *e, fl, out, d + 1);
                    }
                }
            }
            Expr::Catch { inner, arms, .. } => {
                self.collect_flow_refs(arena, *inner, fl, out, d + 1);
                for a in arms {
                    if let Some(&s) = a.body.last()
                        && let Stmt::Expr(e) = arena.get_stmt(s).0
                    {
                        self.collect_flow_refs(arena, *e, fl, out, d + 1);
                    }
                }
            }
            Expr::Trust { body, .. } => {
                if let Some(&s) = body.last()
                    && let Stmt::Expr(e) = arena.get_stmt(s).0
                {
                    self.collect_flow_refs(arena, *e, fl, out, d + 1);
                }
            }
            Expr::Call { args, .. } => match self.expr_res.get(&id) {
                Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) => {
                    let fm = fl.rb.return_mask(f.0 as usize) | fl.ra[f.0 as usize];
                    if let Some(ExprRes::MethodCall { recv, .. }) = self.expr_res.get(&id)
                        && fm & 1 != 0
                    {
                        self.flow_place_locals(arena, *recv, fl, out);
                    }
                    for (ai, a) in args.iter().enumerate() {
                        let pi = self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai);
                        if pi < 63 && fm & (1u64 << (pi + 1)) != 0 {
                            self.collect_flow_refs(arena, a.value, fl, out, d + 1);
                        }
                    }
                }
                Some(ExprRes::EnumConstruct(..)) => {
                    for a in args {
                        self.collect_flow_refs(arena, a.value, fl, out, d + 1);
                    }
                }
                _ => {}
            },
            Expr::Lambda { .. } => {
                if let Some(ExprRes::Closure { captures, .. }) = self.expr_res.get(&id) {
                    for (cn, oci, is_s) in captures {
                        if let Some(oc) = *oci
                            && fl.in_lambda
                        {
                            push(out, &format!("__cap_{oc}"));
                        } else if *is_s {
                            push(out, "self");
                        } else {
                            push(out, cn);
                        }
                    }
                }
            }
            _ => {}
        }
    }

    pub(in crate::check) fn flow_owner_ptr(&self, id: ExprId, fl: &FlowCtx<'_>) -> bool {
        self.is_ty(id, |t| {
            matches!(t, Ty::Ptr { inner, is_const: false }
            if crate::check::layout::value_node(&self.types, *inner, false).is_some_and(|i| fl.rb.owning[i]))
        })
    }

    pub(in crate::check) fn flow_close_arg(
        &self,
        arena: &Arena,
        call: ExprId,
        arg: ExprId,
        fl: &mut FlowCtx<'_>,
        wrap: bool,
    ) {
        // Closing &state.buf affects the same receiver as state.buf.close().
        if let Expr::AddrOf(field) = *arena.get_expr(arg).0
            && matches!(arena.get_expr(field).0, Expr::Field { .. })
            && self.flow_owner_ptr(arg, fl)
        {
            self.close_receiver(arena, call, field, fl, wrap);
            return;
        }
        let wrap = wrap || self.field_pointer(arena, arg, fl);
        let dm = self.direct_mask_ext(arena, arg, fl, wrap, 0);
        fl.close |= dm;
        if wrap {
            fl.close_p |= dm;
        }
    }

    // A local slot can be rebound along just one branch, so a field source survives joins.
    pub(in crate::check) fn field_pointer(&self, arena: &Arena, id: ExprId, fl: &FlowCtx<'_>) -> bool {
        if !self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) {
            return false;
        }
        let tail = |body: &[StmtId]| match body.last().map(|s| arena.get_stmt(*s).0) {
            Some(Stmt::Expr(e)) => self.field_pointer(arena, *e, fl),
            _ => true,
        };
        match arena.get_expr(id).0 {
            Expr::Ident(_) => match self.expr_res.get(&id) {
                Some(ExprRes::Local(n)) => fl.field_ptrs.contains(n),
                Some(ExprRes::SelfField(..) | ExprRes::WithField(..) | ExprRes::Capture(..)) => true,
                _ => false,
            },
            Expr::AddrOf(_) => false,
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                tail(then_body) || tail(else_body) || elifs.iter().any(|(_, _, b)| tail(b))
            }
            Expr::MatchExpr { arms, .. } => arms.iter().any(|arm| tail(&arm.body)),
            Expr::Call { .. } => {
                self.forwarded_arg(arena, id, None).is_none_or(|arg| self.field_pointer(arena, arg, fl))
            }
            _ => true,
        }
    }

    pub(in crate::check) fn track_flow_bind(&self, arena: &Arena, name: &str, val: ExprId, fl: &mut FlowCtx<'_>) {
        if self.field_pointer(arena, val, fl) {
            fl.field_ptrs.insert(name.to_string());
        }
        if self.is_interior_ptr(arena, val, fl) {
            fl.interior_ptrs.insert(name.to_string());
        } else {
            fl.non_interior_ptrs.insert(name.to_string());
        }
        if self.is_global_flow(arena, val, fl) {
            fl.glob_locals.insert(name.to_string());
        }
        let mut refs = Vec::new();
        self.collect_flow_refs(arena, val, fl, &mut refs, 0);
        if !refs.is_empty() {
            let entry = fl.pts.entry(name.to_string()).or_default();
            for r in refs {
                if r != name {
                    entry.insert(r);
                }
            }
        }
    }

    pub(in crate::check) fn flow_store_targets(&self, arena: &Arena, target: ExprId, fl: &FlowCtx<'_>) -> Vec<String> {
        let mut steps = Vec::new();
        let mut cur = target;
        loop {
            match *arena.get_expr(cur).0 {
                Expr::Deref(b) => {
                    steps.push(FlowStep::Deref);
                    cur = b;
                }
                Expr::Field { base, .. } => {
                    if self.is_ty(base, |t| matches!(t, Ty::Ptr { .. })) {
                        steps.push(FlowStep::Deref);
                    }
                    cur = base;
                }
                Expr::Index { base, .. } => {
                    if self.is_ty(base, |t| matches!(t, Ty::Ptr { .. })) {
                        steps.push(FlowStep::Deref);
                        cur = base;
                    } else if self.is_ty(base, |t| matches!(t, Ty::Slice { .. } | Ty::Bytes)) {
                        steps.push(FlowStep::Slice);
                        cur = Self::store_base(arena, base);
                    } else {
                        cur = base;
                    }
                }
                Expr::Slice { base, .. } => {
                    steps.push(FlowStep::Slice);
                    cur = base;
                }
                Expr::Cast { inner, .. } | Expr::AddrOf(inner) | Expr::Try(inner) => cur = inner,
                _ => break,
            }
        }
        let mut cur_names = Vec::new();
        let root_key = |r: Option<&ExprRes>| match r {
            Some(ExprRes::Local(n) | ExprRes::WithField(n, ..)) => Some(n.clone()),
            Some(ExprRes::Capture(ci, _)) if fl.in_lambda => Some(format!("__cap_{ci}")),
            _ => None,
        };
        if steps.is_empty() {
            if let Some(k) = root_key(self.expr_res.get(&cur)) {
                cur_names.push(k);
            }
            return cur_names;
        }
        steps.reverse();
        if let Some(k) = root_key(self.expr_res.get(&cur)) {
            cur_names.push(k);
        } else {
            self.collect_flow_refs(arena, cur, fl, &mut cur_names, 0);
            steps.remove(0);
        }
        for _ in steps {
            let mut next = Vec::new();
            for n in &cur_names {
                if let Some(ps) = fl.pts.get(n) {
                    for p in ps {
                        if !next.iter().any(|x| x == p) {
                            next.push(p.clone());
                        }
                    }
                }
            }
            cur_names = next;
        }
        cur_names
    }
}
