//! Slice bounds and operand separation at direct calls.
use super::*;
use super::super::{safety::cursor, safety_arena, safety_field::distinct_call_fields, safety_util};

impl SCtx {
    pub(in super::super) fn forget_views(&mut self, st: &mut State, v: VarId) {
        st.split_facts.forget(v);
        self.forget_records(v, None);
        self.auto.guard_views.retain(|&(p, g)| p != v && g != v);
    }

    pub(in super::super) fn remember_split(&self, st: &mut State, v: VarId, depth: u32, range: Range) {
        if self.splits.addressed.iter().any(|&a| a == v || range.touches(a)) { return; }
        st.split_facts.remember(v, depth, range);
    }
}

impl Checker<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn separate_slices(&self, sc: &mut SCtx, st: &State, writer: Writer, b: VarId,
        key: u32, via: Option<Inputs<'_>>, chain: &mut Option<u64>) -> bool {
        let Some(y) = st.split_facts.get(b) else { return false };
        let x = match writer {
            Writer::Slice(x) => x,
            Writer::Local(a, _) => match st.split_facts.get(a) { Some(x) => x, None => return false },
        };
        sc.auto.proof_uses += 1;
        if st.split_facts.separate(x, y) { return true; }
        // Only live views passed together in this call can witness a chain.
        let (Writer::Local(a, _), Some(ctx)) = (writer, via) else { return false };
        if sc.in_trust || st.split_facts.len() < 3 { return false; }
        let call = ExprId(key ^ (1 << 30));
        let Some((Expr::Call { args, .. }, _)) = ctx.0.exprs.get(call.0 as usize) else { return false };
        let n = args.len();
        if !(3..64).contains(&n) { return false; }
        let offset = usize::from(matches!(self.expr_res.get(&call), Some(ExprRes::MethodCall { .. })));
        let (mut i, mut j) = (n, n);
        for (k, arg) in args.iter().enumerate() {
            if self.scalar_leaf(ctx.0, arg.value, false) { continue; }
            let Some(ExprRes::Local(n)) = self.expr_res.get(&arg.value) else { return false };
            let Some(v) = sc.lookup(n) else { return false };
            if ctx.2.invalidated.contains_key(&v) { return false; }
            if v == a { i = k; }
            if v == b { j = k; }
        }
        i < n && j < n && self.sibling_args(ctx, sc, call, i + offset, j + offset, chain)
    }

    // Direct slices of one scalar array have a common origin. A slice descriptor
    // and a dynamic split point must stay fixed during argument evaluation.
    // Only read local bounds when every intervening operand is side-effect-free.
    pub(in super::super) fn slice_arg(&self, arena: &Arena, sc: &SCtx, st: &State,
        mut id: ExprId, dynamic: bool) -> Option<Range> {
        if dynamic && let Some(ExprRes::Local(name)) = self.expr_res.get(&id) {
            return st.split_facts.get(sc.lookup(name)?);
        }
        // An outer [..] preserves the inner range without evaluating any new bounds.
        while let Expr::Slice { base, start: None, end: None } = *arena.get_expr(id).0
            && matches!(arena.get_expr(base).0, Expr::Slice { .. }) { id = base; }
        let Expr::Slice { base, start, end } = *arena.get_expr(id).0 else { return None };
        let ExprRes::Local(name) = self.expr_res.get(&base)? else { return None };
        let ty = self.expr_ty[base.0 as usize];
        if ty == NO_TY { return None; }
        let (elem, len) = match *self.types.get(ty) {
            Ty::Array { inner, len } => (inner, len),
            Ty::Bytes if dynamic => (self.types.u8_, u64::MAX),
            Ty::Slice { inner, .. } if dynamic => (inner, u64::MAX),
            _ => return None,
        };
        if !matches!(self.types.get(elem), Ty::Int { .. } | Ty::Float { .. } | Ty::Bool) { return None; }
        let bound = |id: ExprId| {
            if self.expr_ty[id.0 as usize] != self.types.u64_ { return None; }
            match (arena.get_expr(id).0, self.expr_res.get(&id)) {
                (Expr::Int(n), _) | (Expr::Ident(_), Some(ExprRes::Const(n))) => Some(Bound::Constant(*n)),
                (Expr::Ident(_), Some(ExprRes::Local(n))) if dynamic => sc.lookup(n).map(Bound::Local),
                (Expr::Field { base, .. }, Some(ExprRes::SliceLen))
                    if matches!(self.expr_res.get(base), Some(ExprRes::Local(n)) if n == name)
                        => Some(Bound::Constant(len)),
                _ => None,
            }
        };
        let limit = Bound::Constant(len);
        let lo = start.map_or(Some(Bound::Constant(0)), bound)?;
        let hi = end.map_or(Some(limit), bound)?;
        if hi.strictly_before(lo) || limit.strictly_before(hi) || limit.strictly_before(lo) { return None; }
        Some(Range { root: sc.lookup(name)?, lo, hi })
    }

    // Each slice checks lo <= hi before the call. A path therefore proves the
    // first slice ends before the last begins, regardless of argument order.
    // The mask uses source positions so intervening scalars never inherit the proof.
    pub(super) fn slice_chain(&self, arena: &Arena, sc: &mut SCtx, st: &State, args: &[CallArg]) -> u64 {
        let mut mask = 0;
        let mut spans: Vec<Range> = Vec::with_capacity(args.len());
        for (k, arg) in args.iter().enumerate() {
            if self.scalar_leaf(arena, arg.value, false) { continue; }
            let Some(r) = self.slice_arg(arena, sc, st, arg.value, true) else { return 0 };
            if sc.splits.addressed.iter().any(|&v| r.touches(v)) { return 0; }
            mask |= 1 << k;
            spans.push(r);
        }
        let n = spans.len();
        if n < 3 || !st.split_facts.align(&mut spans) { return 0; }
        let mut before = [0u64; 64];
        for (i, a) in spans.iter().enumerate() {
            for (j, b) in spans.iter().enumerate() {
                if a.hi.at_most(b.lo) { before[i] |= 1 << j; }
            }
        }
        for k in 0..n {
            let next = before[k];
            for row in &mut before[..n] {
                if *row & (1 << k) != 0 { *row |= next; }
            }
        }
        for i in 0..n {
            for j in 0..i {
                if before[i] & (1 << j) == 0 && before[j] & (1 << i) == 0 { return 0; }
            }
        }
        sc.auto.proof_uses += 1;
        mask
    }

    // Only direct arrays and owned buffers keep their field through indexing or slicing.
    // A stored pointer or slice, even in a sibling field, can refer back to it.
    fn inline_arg(&self, (arena, sum, st): Inputs<'_>, sc: &SCtx,
        mut id: ExprId, receiver: bool) -> Option<(VarId, usize, bool)> {
        if !receiver && let Some(ExprRes::Local(name)) = self.expr_res.get(&id)
            && self.immutable_view(self.expr_ty[id.0 as usize]) {
            let v = sc.lookup(name)?;
            let root = st.sole_owner(v)?;
            let slot = *st.fields.get(&(v, root))?;
            if slot >= cursor::ADVANCE || st.inherited.contains(&(v, root))
                || st.invalidated.contains_key(&v) { return None; }
            return Some((root, slot, true));
        }
        if let Expr::Cast { inner, .. } = *arena.get_expr(id).0 && self.is_ty(id, |t| matches!(t, Ty::Str)) {
            id = inner;
        }
        if receiver && let Expr::AddrOf(place) = *arena.get_expr(id).0 { id = place; }
        let (field, view) = match *arena.get_expr(id).0 {
            Expr::Index { base, .. } if receiver => (base, true),
            _ if receiver => self.scalar_storage(id).then_some((id, true))?,
            Expr::Slice { base, .. } => {
                if let Some(src) = self.storage_view(arena, sum, base) { (src, true) } else { (base, true) }
            }
            Expr::AddrOf(place) => (place, false),
            Expr::Call { .. } => (self.storage_view(arena, sum, id)?, true),
            _ => (id, true), // Implicit array-to-slice conversion.
        };
        let ty = self.expr_ty[field.0 as usize];
        if ty == NO_TY { return None; }
        let elem = match self.vec_buf_elem(ty) {
            Some((_, false, elem)) if receiver || id != field => elem,
            _ if view && !matches!(self.types.get(ty), Ty::Array { .. }) => return None,
            _ => ty,
        };
        if elem == NO_TY { return None; }
        if safety_util::is_escape_ty(&self.types, elem, &mut Vec::new())
            && (view || !self.isolated(elem, &mut 32, true, true)) { return None; }
        if let Some((root, slot)) = self.owned_element_slot(arena, field, sc, st) {
            return Some((root, slot, view));
        }
        match *self.expr_res.get(&field)? {
            ExprRes::SelfField(_, slot) => Some((sc.self_vid?, slot, view)),
            ExprRes::FieldAccess(_, slot) => {
                let Expr::Field { base, .. } = *arena.get_expr(field).0 else { return None };
                let ExprRes::Local(name) = self.expr_res.get(&base)? else { return None };
                Some((sc.lookup(name)?, slot, view))
            }
            _ => None,
        }
    }

    // Existing subslices still describe the old storage. Keep its enclosing
    // interval before evaluating a replacement that may itself be a subslice.
    pub(in super::super) fn replace_slice(&self, arena: &Arena, sc: &mut SCtx, st: &mut State,
        v: VarId, ty: TyId, rhs: ExprId) -> Option<Range> {
        if ty == NO_TY || !matches!(self.types.get(ty), Ty::Slice { .. } | Ty::Bytes) { return None; }
        let parent = st.split_facts.get(v);
        if let Some(p) = parent {
            for (_, _, x) in &mut st.split_facts.named {
                if x.root == v { *x = p; }
            }
        }
        let x = self.slice_arg(arena, sc, st, rhs, true)?;
        if x.root == v { parent } else { Some(x) }
    }

    fn operand_call(&self, sum: &SafetySummaries, id: ExprId) -> Option<(usize, Option<ExprId>, bool)> {
        let (f, recv) = match self.expr_res.get(&id)? {
            ExprRes::Fn(f) => (f.0 as usize, None),
            ExprRes::MethodCall { func, recv } => (func.0 as usize, Some(*recv)),
            _ => return None,
        };
        if self.fns[f].params.len() >= 64 || !sum.fn_stores_arg[f].is_empty() { return None; }
        Some((f, recv, sum.fn_ret_borrows[f] | sum.fn_ret_arena[f] | sum.fn_stores_global[f] == 0))
    }

    fn split_receiver(&self, sum: &SafetySummaries, f: usize, base: ExprId) -> bool {
        let sig = &self.fns[f];
        self.is_local_expr(base) && self.isolated_storage(self.expr_ty[base.0 as usize], &mut 32)
            && !sum.is_owning_expr(&self.types, &self.expr_ty, base) && !sig.has_trust && !sig.has_arena_trust
            && (sig.declared_effects.0 | sig.inferred_effects.0) & Effects::MEM.0 == 0
    }

    // Preserve the actual inline writer's interval. A disjoint argument cannot
    // stand in for it, since another live view may overlap only the writer.
    pub(in super::super) fn computed_writer(&self, arena: &Arena, sum: &SafetySummaries, sc: &mut SCtx,
        st: &State, key: u32,
        (id, orig, via, store): (ExprId, ExprId, Option<TyId>, bool)) -> Option<Writer> {
        if (store || self.guard_update(arena, sc, sum, orig, key))
            && let Some(v) = self.guard_source(arena, sum, sc, st, id) {
            return Some(Writer::Local(v, None));
        }
        if !matches!(arena.get_expr(id).0, Expr::Slice { .. }) {
            return self.offset_local(arena, sc, id, via).map(|v| Writer::Local(v, None));
        }
        let ty = via?;
        if sc.in_trust || st.split_facts.is_empty() || ty == NO_TY
            || !matches!(self.types.get(ty), Ty::Slice { .. } | Ty::Bytes) { return None; }
        let call = ExprId(key ^ (1 << 30));
        let (f, recv, true) = self.operand_call(sum, call)? else { return None };
        if let Some(base) = recv {
            if !self.split_receiver(sum, f, base) { return None; }
        } else if self.fns[f].recv.is_some() || self.fns[f].recv_enum.is_some() { return None; }
        let Expr::Call { args, .. } = arena.get_expr(call).0 else { return None };
        let mut writer = None;
        for arg in args {
            if literal(arena, arg.value) || self.scalar_leaf(arena, arg.value, false) { continue; }
            let part = self.slice_arg(arena, sc, st, arg.value, true)?;
            if sc.splits.addressed.iter().any(|&v| part.touches(v)) { return None; }
            if arg.value == id { writer = Some(Writer::Slice(part)); }
        }
        writer
    }

    // Only relax the conflict between these operands, never the mutation checks.
    pub(super) fn sibling_args(&self, (arena, sum, st): Inputs<'_>, sc: &mut SCtx,
        id: ExprId, i: usize, j: usize, chain: &mut Option<u64>) -> bool {
        let Expr::Call { args, .. } = arena.get_expr(id).0 else { return false };
        let Some((f, recv, no_escape)) = self.operand_call(sum, id) else { return false };
        let sig = &self.fns[f];
        // Evaluating other arguments cannot change the split point or either descriptor.
        let pair = |i: usize, j: usize| {
            i < args.len() && j < args.len() && i != j && args.iter().enumerate().all(|(k, arg)|
                k == i || k == j || literal(arena, arg.value) || self.scalar_leaf(arena, arg.value, false))
        };
        let mut ordered = |sc: &mut SCtx, i: usize, j: usize| {
            if args.len() < 3 || args.len() != sig.params.len() { return false; }
            let mask = *chain.get_or_insert_with(|| self.slice_chain(arena, sc, st, args));
            mask & (1 << i) != 0 && mask & (1 << j) != 0
        };
        let inline = |k: usize| self.inline_arg((arena, sum, st), sc, args.get(k)?.value, false);
        if let Some(base) = recv {
            if !no_escape { return false; }
            if i == 0 && j == 1 && args.len() == 1 {
                if self.is_local_expr(args[0].value) && !matches!(self.expr_res.get(&base),
                    Some(ExprRes::FieldAccess(..) | ExprRes::SelfField(..))) { return false; }
                return matches!((self.inline_arg((arena, sum, st), sc, base, true), inline(0)),
                    (Some((a, x, _)), Some((b, y, true))) if a == b && distinct_call_fields(x, y));
            }
            // Group zero is the receiver. Explicit operands stay in source order.
            if i == 0 || j == 0 { return false; }
            if !self.split_receiver(sum, f, base) { return false; }
            if !pair(i - 1, j - 1) { return ordered(sc, i - 1, j - 1); }
            if let (Some(ExprRes::Local(a)), Some(ExprRes::Local(b))) = (
                self.expr_res.get(&args[i - 1].value), self.expr_res.get(&args[j - 1].value))
                && let (Some(a), Some(b)) = (sc.lookup(a), sc.lookup(b))
                && st.split_facts.disjoint_locals(a, b) {
                sc.auto.proof_uses += 1;
                return true;
            }
            let Some(x) = self.slice_arg(arena, sc, st, args[i - 1].value, true) else { return false };
            let Some(y) = self.slice_arg(arena, sc, st, args[j - 1].value, true) else { return false };
            if sc.splits.addressed.iter().any(|&v| x.touches(v) || y.touches(v)) { return false; }
            sc.auto.proof_uses += 1;
            return st.split_facts.separate(x, y);
        }
        if sig.recv.is_some() || sig.recv_enum.is_some() { return false; }
        let local = |k: usize| args.get(k).is_some_and(|p| self.is_local_expr(p.value));
        let direct = |k: usize| args.get(k).is_some_and(|p|
            matches!(arena.get_expr(p.value).0, Expr::AddrOf(_) | Expr::Call { .. }));
        let descriptor = |k: usize| {
            let id = args.get(k)?.value;
            if !matches!(arena.get_expr(id).0, Expr::Ident(_)) { return None; }
            let ExprRes::Local(name) = self.expr_res.get(&id)? else { return None };
            sc.lookup(name)
        };
        if no_escape && pair(i, j)
            && let (Some(a), Some(b)) = (descriptor(i), descriptor(j))
            && st.split_facts.disjoint_locals(a, b) {
            sc.auto.proof_uses += 1;
            return true;
        }
        if no_escape && (!(local(i) || local(j)) || (direct(i) || direct(j)) && pair(i, j))
            && let (Some((a, x, left_view)), Some((b, y, right_view))) = (inline(i), inline(j)) {
            return (left_view || right_view) && a == b && distinct_call_fields(x, y);
        }
        if no_escape && ordered(sc, i, j) { return true; }
        let dynamic = pair(i, j);
        let part = |arg: &CallArg| self.slice_arg(arena, sc, st, arg.value, dynamic);
        if no_escape && let (Some(x), Some(y)) = (args.get(i).and_then(part), args.get(j).and_then(part)) {
            if !st.split_facts.is_empty() { sc.auto.proof_uses += 1; }
            return st.split_facts.separate(x, y);
        }
        let field = |idx| {
            let arg: &CallArg = args.get(idx)?;
            let ty = self.expr_ty[arg.value.0 as usize];
            if ty == NO_TY { return None; }
            let Ty::Ptr {inner, ..} = *self.types.get(ty) else { return None };
            // Distinct inline addresses need not imply distinct stored pointers.
            if safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(), inner, &mut Vec::new()) { return None; }
            let ExprRes::Local(name) = self.expr_res.get(&arg.value)? else { return None };
            sc.lookup(name)
        };
        matches!((field(i), field(j)), (Some(a), Some(b)) if st.separate_storage(a, b, false))
    }
}
