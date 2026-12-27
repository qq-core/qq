//! Field-precise self-slot indirect store summaries (`sm.ctx.text = sm.buf.as_str()`, `sm.save()`, `save(&sm)`).
use super::*;

mod apply;
mod scan;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(in super::super) enum SelfSrc {
    SelfStorage,
    SelfArena,
    Field(usize),
    FieldArena(usize),
    Any,
}

#[derive(Clone, PartialEq, Eq, Default)]
pub(in super::super) struct SelfStoreSummary {
    pub pairs: Vec<(usize, SelfSrc)>,
}

impl SelfStoreSummary {
    pub(in super::super) fn is_empty(&self) -> bool {
        self.pairs.is_empty()
    }
    fn push(&mut self, dst: usize, src: SelfSrc) {
        if !self.pairs.contains(&(dst, src)) {
            self.pairs.push((dst, src));
        }
    }
    pub(in super::super) fn merge_from(&mut self, other: &Self) -> bool {
        let mut ch = false;
        for &p in &other.pairs {
            if !self.pairs.contains(&p) {
                self.pairs.push(p);
                ch = true;
            }
        }
        ch
    }
}

#[derive(Default)]
pub(in super::super) struct SelfStoreSummaries {
    pub fn_slot: FxMap<(FnId, usize), SelfStoreSummary>,
    pub iface_slot: FxMap<(IfaceId, usize, usize), SelfStoreSummary>,
    pub fnptr_slot: FxMap<(TyId, usize), SelfStoreSummary>,
}

#[derive(Default)]
struct LocalFlow {
    ptr_fields: FxMap<String, Vec<usize>>,
    val_srcs: FxMap<String, Vec<SelfSrc>>,
    field_srcs: FxMap<usize, Vec<SelfSrc>>,
    with_ptrs: FxMap<String, Vec<usize>>,
}

fn push_src(v: &mut Vec<SelfSrc>, s: SelfSrc) {
    if !v.contains(&s) {
        v.push(s);
    }
}
fn to_arena(s: SelfSrc, ao: bool) -> SelfSrc {
    if !ao {
        return s;
    }
    match s {
        SelfSrc::SelfStorage => SelfSrc::SelfArena,
        SelfSrc::Field(o) => SelfSrc::FieldArena(o),
        x => x,
    }
}

impl LocalFlow {
    fn push_ptr(map: &mut FxMap<String, Vec<usize>>, k: &str, off: usize) {
        let v = map.entry(k.to_string()).or_default();
        if !v.contains(&off) {
            v.push(off);
        }
    }
    fn add_val(&mut self, k: &str, srcs: &[SelfSrc]) {
        if !srcs.is_empty() {
            let v = self.val_srcs.entry(k.to_string()).or_default();
            for &s in srcs {
                push_src(v, s);
            }
        }
    }
    fn add_field(&mut self, off: usize, srcs: &[SelfSrc]) {
        if !srcs.is_empty() {
            let v = self.field_srcs.entry(off).or_default();
            for &s in srcs {
                if s != SelfSrc::Field(off) {
                    push_src(v, s);
                }
            }
        }
    }
}

impl Checker<'_> {
    fn is_slot_root(&self, id: ExprId, slot: usize, param: Option<&str>) -> bool {
        matches!(
            self.expr_res.get(&id),
            Some(ExprRes::Local(n)) if (slot == 0 && n == "self") || param.is_some_and(|p| p == n)
        )
    }
    fn is_ptr_or_slice(&self, ty: TyId) -> bool {
        ty != NO_TY && matches!(self.types.get(ty), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)
    }

    fn slot_field_access(
        &self,
        arena: &Arena,
        mut id: ExprId,
        slot: usize,
        param: Option<&str>,
        lf: &LocalFlow,
    ) -> Option<(usize, bool)> {
        let (mut ptr_off, mut derefed, mut off, mut has_field) = (None, false, 0usize, false);
        loop {
            match self.expr_res.get(&id) {
                Some(&ExprRes::SelfField(sid, idx)) if slot == 0 => {
                    let f = &self.types.structs[sid.0 as usize].fields[idx];
                    let fo = f.offset as usize;
                    return if derefed {
                        self.is_ptr_or_slice(f.ty).then_some((fo, true)).or(ptr_off.map(|o| (o, true)))
                    } else {
                        Some((fo + off, false))
                    };
                }
                Some(ExprRes::WithField(wn, ..)) => {
                    return lf.with_ptrs.get(wn).and_then(|v| v.first().copied()).map(|po| (po, true));
                }
                Some(ExprRes::Local(n)) => {
                    if (slot == 0 && n == "self") || param.is_some_and(|p| p == n) {
                        return ptr_off.map(|o| (o, true)).or_else(|| has_field.then_some((off, false)));
                    }
                    return lf.ptr_fields.get(n).and_then(|v| v.first().copied()).map(|po| (po, true));
                }
                _ => {}
            }
            match *arena.get_expr(id).0 {
                Expr::Deref(b) => {
                    (derefed, ptr_off, off, has_field) = (true, None, 0, false);
                    id = b;
                }
                Expr::Field { base, .. } => {
                    let b_ptr = self.is_ty(base, |t| matches!(t, Ty::Ptr { .. }));
                    if let Some(&ExprRes::FieldAccess(sid, idx)) = self.expr_res.get(&id) {
                        let f = &self.types.structs[sid.0 as usize].fields[idx];
                        let fo = f.offset as usize;
                        if b_ptr {
                            if self.is_slot_root(base, slot, param) {
                                return if derefed {
                                    self.is_ptr_or_slice(f.ty).then_some((fo, true)).or(ptr_off.map(|o| (o, true)))
                                } else {
                                    Some((fo + off, false))
                                };
                            }
                            (derefed, ptr_off, off, has_field) = (true, None, 0, false);
                        } else if derefed {
                            if ptr_off.is_none() && self.is_ptr_or_slice(f.ty) {
                                ptr_off = Some(fo);
                            } else if let Some(po) = ptr_off {
                                ptr_off = Some(fo + po);
                            }
                            (off, has_field) = (0, false);
                        } else {
                            off += fo;
                            has_field = true;
                        }
                    } else if b_ptr {
                        (derefed, ptr_off, off, has_field) = (true, None, 0, false);
                    }
                    id = base;
                }
                Expr::Index { base, .. } => {
                    if self.is_ty(base, |t| matches!(t, Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)) {
                        (derefed, ptr_off, off, has_field) = (true, None, 0, false);
                    }
                    id = base;
                }
                Expr::Slice { base, .. } | Expr::AddrOf(base) | Expr::Try(base) | Expr::Cast { inner: base, .. } => {
                    id = base
                }
                _ => return None,
            }
        }
    }

    fn push_field_or_aliased(lf: &LocalFlow, fo: usize, ao: bool, out: &mut Vec<SelfSrc>) {
        push_src(out, to_arena(SelfSrc::Field(fo), ao));
        if let Some(extra) = lf.field_srcs.get(&fo) {
            for &e in extra {
                push_src(out, to_arena(e, ao));
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn collect_self_srcs(
        &self,
        arena: &Arena,
        id: ExprId,
        slot: usize,
        param: Option<&str>,
        sum: &SafetySummaries,
        lf: &LocalFlow,
        out: &mut Vec<SelfSrc>,
        d: u32,
    ) {
        let ty = self.expr_ty[id.0 as usize];
        if ty == NO_TY || !is_escape_ty(&self.types, ty, &mut Vec::new()) {
            return;
        }
        if d > 16 {
            push_src(out, SelfSrc::Any);
            return;
        }
        let mut go = |e: ExprId| self.collect_self_srcs(arena, e, slot, param, sum, lf, out, d + 1);
        match arena.get_expr(id).0 {
            Expr::AddrOf(inner) => match self.slot_field_access(arena, *inner, slot, param, lf) {
                Some((fo, true)) => Self::push_field_or_aliased(lf, fo, false, out),
                Some((_, false)) => push_src(out, SelfSrc::SelfStorage),
                None if self.is_slot_root(*inner, slot, param) => push_src(out, SelfSrc::SelfStorage),
                None => go(*inner),
            },
            Expr::Slice { base, .. } => match self.slot_field_access(arena, *base, slot, param, lf) {
                Some((fo, derefed)) => {
                    let bt = self.expr_ty[base.0 as usize];
                    let own = !derefed
                        && bt != NO_TY
                        && (matches!(self.types.get(bt), Ty::Array { .. }) || sum.is_owning_ty(&self.types, bt));
                    if own {
                        push_src(out, SelfSrc::SelfStorage);
                    } else {
                        Self::push_field_or_aliased(lf, fo, false, out);
                    }
                }
                None => go(*base),
            },
            Expr::Ident(n) => {
                if let Some(ExprRes::Local(_)) = self.expr_res.get(&id) {
                    if self.is_slot_root(id, slot, param) {
                        return;
                    }
                    if let Some(vs) = lf.val_srcs.get(n) {
                        for &s in vs {
                            push_src(out, s);
                        }
                    }
                    if let Some(ps) = lf.ptr_fields.get(n) {
                        for &po in ps {
                            Self::push_field_or_aliased(lf, po, false, out);
                        }
                    }
                } else if let Some((fo, _)) = self.slot_field_access(arena, id, slot, param, lf) {
                    Self::push_field_or_aliased(lf, fo, false, out);
                }
            }
            Expr::Field { .. } | Expr::Index { .. } | Expr::Deref(_) => {
                if let Some((fo, derefed)) = self.slot_field_access(arena, id, slot, param, lf) {
                    if !derefed && matches!(arena.get_expr(id).0, Expr::Field { name, .. } if name == "ptr") {
                        push_src(out, SelfSrc::SelfStorage);
                    } else {
                        Self::push_field_or_aliased(lf, fo, false, out);
                    }
                } else if self.is_slot_root(id, slot, param) {
                    push_src(out, SelfSrc::Any);
                } else if let Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Deref(base) =
                    arena.get_expr(id).0
                {
                    go(*base);
                }
            }
            Expr::Cast { inner, .. } | Expr::Try(inner) => go(*inner),
            Expr::StructLit { fields, .. } => {
                for f in fields {
                    go(f.value);
                }
            }
            Expr::ArrayLit(es) => {
                for &e in es {
                    go(e);
                }
            }
            Expr::Coalesce { lhs, rhs } | Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } => {
                go(*lhs);
                go(*rhs);
            }
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                for b in [then_body.as_slice(), else_body.as_slice()]
                    .into_iter()
                    .chain(elifs.iter().map(|(_, _, b)| b.as_slice()))
                {
                    if let Some(&s) = b.last()
                        && let Stmt::Expr(e) = arena.get_stmt(s).0
                    {
                        go(*e);
                    }
                }
            }
            Expr::MatchExpr { arms, .. } => {
                for a in arms {
                    if let Some(&s) = a.body.last()
                        && let Stmt::Expr(e) = arena.get_stmt(s).0
                    {
                        go(*e);
                    }
                }
            }
            Expr::Catch { inner, arms, .. } => {
                go(*inner);
                for a in arms {
                    if let Some(&s) = a.body.last()
                        && let Stmt::Expr(e) = arena.get_stmt(s).0
                    {
                        go(*e);
                    }
                }
            }
            Expr::Trust { body, .. } => {
                if let Some(&s) = body.last()
                    && let Stmt::Expr(e) = arena.get_stmt(s).0
                {
                    go(*e);
                }
            }
            Expr::Call { args, .. } => match self.expr_res.get(&id) {
                Some(&ExprRes::MethodCall { recv, func }) => {
                    let (rb, ra) = (sum.fn_ret_borrows[func.0 as usize], sum.fn_ret_arena[func.0 as usize]);
                    if (rb | ra) & 1 != 0 {
                        let ao = rb & 1 == 0;
                        if let Some((fo, derefed)) = self.slot_field_access(arena, recv, slot, param, lf) {
                            let rt = self.expr_ty[recv.0 as usize];
                            if !derefed && rt != NO_TY && sum.is_owning_ty(&self.types, rt) {
                                push_src(out, to_arena(SelfSrc::SelfStorage, ao));
                            } else {
                                Self::push_field_or_aliased(lf, fo, ao, out);
                            }
                        } else {
                            let mut sub = Vec::new();
                            self.collect_self_srcs(arena, recv, slot, param, sum, lf, &mut sub, d + 1);
                            for s in sub {
                                push_src(out, to_arena(s, ao));
                            }
                        }
                    }
                    self.collect_call_arg_srcs(arena, id, args, rb, ra, slot, param, sum, lf, out, d);
                }
                Some(&ExprRes::Fn(func)) => self.collect_call_arg_srcs(
                    arena,
                    id,
                    args,
                    sum.fn_ret_borrows[func.0 as usize],
                    sum.fn_ret_arena[func.0 as usize],
                    slot,
                    param,
                    sum,
                    lf,
                    out,
                    d,
                ),
                Some(ExprRes::EnumConstruct(..)) => {
                    for a in args {
                        go(a.value);
                    }
                }
                _ => {}
            },
            _ => {}
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn collect_call_arg_srcs(
        &self,
        arena: &Arena,
        id: ExprId,
        args: &[CallArg],
        rb: u64,
        ra: u64,
        slot: usize,
        param: Option<&str>,
        sum: &SafetySummaries,
        lf: &LocalFlow,
        out: &mut Vec<SelfSrc>,
        d: u32,
    ) {
        let fm = rb | ra;
        for (ai, a) in args.iter().enumerate() {
            let pi = self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let bit = 1u64 << (pi + 1).min(63);
            if pi >= 63 || fm & bit != 0 {
                let ao = pi < 63 && rb & bit == 0;
                let mut sub = Vec::new();
                self.collect_self_srcs(arena, a.value, slot, param, sum, lf, &mut sub, d + 1);
                for s in sub {
                    push_src(out, to_arena(s, ao));
                }
            }
        }
    }
}
