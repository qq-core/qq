//! Inline arrays use record offsets. Indirect containers retain a separate element base.
use super::*;

// Expand small axes separately. Larger axes retain their stride without allocating per element.
const MAX_SLOTS: usize = 16;

impl Checker<'_> {
    fn is_indexable_container(&self, ty: TyId) -> bool {
        ty != NO_TY && (matches!(self.types.get(ty), Ty::Array { .. } | Ty::Slice { .. })
            || self.vec_buf_elem(ty).is_some())
    }

    pub(in super::super) fn intra_field_place(&self, arena: &Arena, id: ExprId, sc: &SCtx) -> Option<IntraPlace> {
        self.intra_place(arena, id, sc, false)
    }

    pub(super) fn intra_place(&self, arena: &Arena, id: ExprId, sc: &SCtx, element: bool) -> Option<IntraPlace> {
        self.intra_location(arena, id, sc, element, 0)
    }

    // The first walk computes the full extent. Only ambiguous indices need another walk.
    pub(in super::super) fn intra_slot(
        &self, arena: &Arena, id: ExprId, sc: &SCtx, mut pl: IntraPlace, slot: usize,
    ) -> IntraPlace {
        if pl.slots > 1 {
            if slot != 0 {
                let Some(next) = self.intra_location(arena, id, sc, true, slot) else { return pl };
                pl.off = next.off;
            }
            pl.sz -= pl.expanded;
            pl.spread -= pl.expanded;
        }
        pl
    }

    fn intra_location(
        &self, arena: &Arena, mut id: ExprId, sc: &SCtx, element: bool, mut slot: usize,
    ) -> Option<IntraPlace> {
        let (mut slots, mut stride, mut expanded) = (1usize, 0, 0);
        let (mut off, mut outer, mut spread) = (0, 0, 0);
        let (mut has, mut indirect) = (false, false);
        let mut leaf = self.expr_ty[id.0 as usize];
        loop {
            let rooted = |vid, prefix| IntraPlace {
                vid, spread, slots, stride, expanded, sz: self.intra_ty_size(leaf) + spread,
                off: if indirect { off } else { off + prefix },
                elem: if indirect { 1 + prefix + outer } else { 0 },
            };
            match self.expr_res.get(&id) {
                Some(&ExprRes::SelfField(sid, idx)) => {
                    let f = &self.types.structs[sid.0 as usize].fields[idx];
                    return Some(rooted(sc.self_vid?, f.offset as usize));
                }
                Some(&ExprRes::WithField(ref wn, sid, idx)) => {
                    let v = sc.with_roots.get(wn)?.vid.or_else(|| sc.lookup(wn))?;
                    let f = &self.types.structs[sid.0 as usize].fields[idx];
                    return Some(rooted(v, f.offset as usize));
                }
                Some(&ExprRes::Capture(ci, _)) if has => return Some(rooted(*sc.cap_vids.get(ci)?, 0)),
                Some(ExprRes::Local(n)) if has => return Some(rooted(sc.lookup(n)?, 0)),
                _ => {}
            }
            match *arena.get_expr(id).0 {
                Expr::Field { base, .. } => {
                    let Some(&ExprRes::FieldAccess(sid, idx)) = self.expr_res.get(&id) else { return None };
                    let f = &self.types.structs[sid.0 as usize].fields[idx];
                    if !has { leaf = f.ty; }
                    if indirect { outer += f.offset as usize; } else { off += f.offset as usize; }
                    id = base;
                }
                Expr::Index { base, idx, .. } => {
                    let ty = self.expr_ty[base.0 as usize];
                    if (!has && !element) || indirect || !self.is_indexable_container(ty) { return None; }
                    if let Ty::Array { inner, len } = *self.types.get(ty) {
                        let step = self.intra_ty_size(inner);
                        let it = self.expr_ty[idx.0 as usize];
                        match (arena.get_expr(idx).0, self.expr_res.get(&idx)) {
                            (Expr::Int(n), _) | (_, Some(ExprRes::Const(n)))
                                if *n < len && it != NO_TY && self.integer_max(it).is_some_and(|max| *n <= max) => {
                                    off += *n as usize * step;
                                }
                            _ if len > 1 => {
                                let len = len as usize;
                                let extent = (len - 1) * step;
                                spread += extent;
                                if slots <= MAX_SLOTS / len {
                                    off += slot % len * step;
                                    slot /= len;
                                    expanded += extent;
                                    slots *= len;
                                } else {
                                    stride = common_stride(stride, step);
                                }
                            }
                            _ => {}
                        }
                    } else {
                        indirect = true;
                    }
                    id = base;
                }
                Expr::Deref(b) if has => { id = b; continue; }
                Expr::Cast { inner, .. } | Expr::AddrOf(inner) | Expr::Try(inner) => { id = inner; continue; }
                _ => return None,
            }
            has = true;
            // Only local and captured pointer roots have a tracked base here.
            if self.is_ty(id, |t| matches!(t, Ty::Ptr { .. }))
                && !matches!(self.expr_res.get(&id), Some(ExprRes::Local(_) | ExprRes::Capture(..))) { return None; }
        }
    }
}

fn common_stride(mut a: usize, mut b: usize) -> usize {
    while b != 0 { (a, b) = (b, a % b); }
    a
}

// An edge copied with an aggregate translates both endpoints by the same amount.
// A direct view assignment repeats only the destination.
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub(in super::super::super) struct IntraPos {
    pub off: usize,
    pub step: usize,
    pub spread: usize,
    pub paired: bool,
    pub tags: u32,
}

impl IntraPos {
    pub(in super::super) fn fixed(off: usize) -> Self { Self { off, ..Self::default() } }

    pub(in super::super) fn shifted(mut self, delta: usize) -> Self {
        self.off += delta;
        self
    }

    // A definite write removes only the fully covered terms, even in the middle of an array.
    fn without(self, sz: usize, off: usize, end: usize) -> (Option<Self>, Option<Self>) {
        if sz > end - off || self.off > end - sz || self.off + self.spread < off {
            return (Some(self), None);
        }
        if self.step == 0 { return (None, None); }
        let lo = off.saturating_sub(self.off).div_ceil(self.step) * self.step;
        let last = self.spread.min(end - sz - self.off);
        if lo > last { return (Some(self), None); }
        let hi = last - last % self.step;
        let left = (lo != 0).then(|| self.subset(0, lo - self.step));
        let right = (hi < self.spread).then(|| self.subset(hi + self.step, self.spread));
        if left.is_some() { (left, right) } else { (right, None) }
    }

    // Clip a progression to the first and last elements that can overlap the other range.
    fn clip(self, sz: usize, other: Self, len: usize) -> Option<(usize, usize)> {
        if other.off == ANY_OFF || self.off == ANY_OFF { return Some((0, self.spread)); }
        if sz == 0 || len == 0 { return None; }
        if !ranges_overlap(self.off, sz + self.spread, other.off, len + other.spread) { return None; }
        let step = common_stride(self.step, other.step);
        if step == 0 { return Some((0, 0)); }
        let gap = (other.off % step + step - self.off % step) % step;
        if gap >= sz && step - gap >= len { return None; }
        if self.step == 0 { return Some((0, 0)); }
        let lo = other.off.saturating_sub(self.off + sz - 1).div_ceil(self.step) * self.step;
        let end = other.off + other.spread + len - 1 - self.off;
        let hi = self.spread.min(end - end % self.step);
        (lo <= hi).then_some((lo, hi))
    }

    pub(in super::super) fn overlaps(self, sz: usize, other: Self, len: usize) -> bool {
        self.clip(sz, other, len).is_some()
    }

    // All relative starts have the same residue modulo the common stride.
    // Keep their enclosing progression even when the first field falls between rows.
    fn project(self, rows: Self, width: usize, sz: usize) -> Option<Self> {
        if sz == 0 || sz > width { return None; }
        let hi = (self.off + self.spread).checked_sub(rows.off)?.min(width - sz);
        let step = common_stride(self.step, rows.step);
        let mut lo = self.off.saturating_sub(rows.off + rows.spread);
        if lo == 0 && step != 0 {
            lo = (self.off % step + step - rows.off % step) % step;
        }
        if lo > hi { return None; }
        if step == 0 || hi - lo < step { return Some(Self { tags: self.tags, ..Self::fixed(lo) }); }
        Some(Self { off: lo, step, spread: (hi - lo) / step * step, ..self })
    }

    fn subset(mut self, lo: usize, hi: usize) -> Self {
        self.off += lo;
        self.spread = hi - lo;
        if self.spread == 0 { self.step = 0; self.paired = false; }
        self
    }

    fn repeated(mut self, place: IntraPlace, delta: usize, paired: bool) -> Self {
        self.off += delta;
        if place.spread > 0 {
            self.step = common_stride(self.step, place.stride);
            self.spread += place.spread;
            self.paired = paired;
        }
        self
    }
}

// Append split tails after the in-place pass. Most writes need no allocation.
fn trim<T: Copy>(
    entries: &mut Vec<T>, off: usize, end: usize,
    range: impl Fn(T) -> (IntraPos, usize, usize), rebase: impl Fn(T, IntraPos) -> T,
) {
    let mut tails = Vec::new();
    entries.retain_mut(|entry| {
        let (dst, sz, elem) = range(*entry);
        if elem != 0 { return true; }
        let (keep, tail) = dst.without(sz, off, end);
        let Some(first) = keep else { return false };
        if let Some(last) = tail { tails.push(rebase(*entry, last)); }
        if first != dst { *entry = rebase(*entry, first); }
        true
    });
    entries.extend(tails);
}

impl IntraBorrow {
    pub(super) fn clear_edges(&mut self, off: usize, end: usize) {
        trim(&mut self.edges, off, end, |e| (e.dst, e.dst_sz, e.elem), |e, dst| {
            let src = if e.dst.paired { e.src + (dst.off - e.dst.off) } else { e.src };
            IntraEdge { dst, src, ..e }
        });
    }

    pub(in super::super) fn clear_invalid(&mut self, off: usize, end: usize) {
        trim(&mut self.invalid, off, end, |iv| (iv.dst, iv.dst_sz, iv.elem), |iv, dst| IntraInv { dst, ..iv });
    }
}

impl IntraEdge {
    pub(super) fn source(self) -> IntraPos {
        if self.dst.paired { IntraPos { off: self.src, ..self.dst } } else { IntraPos::fixed(self.src) }
    }

    pub(super) fn invalidated(self, pos: IntraPos, sz: usize) -> Option<IntraPos> {
        let (lo, hi) = self.source().clip(self.src_sz, pos, sz)?;
        let dst = if self.dst.paired { self.dst.subset(lo, hi) } else { self.dst };
        Some(IntraPos { paired: false, ..dst })
    }

    fn project(self, rows: IntraPos, width: usize) -> Option<Self> {
        if self.dst.paired {
            // Project both ends together to preserve their displacement.
            let off = self.dst.off.min(self.src);
            let end = (self.dst.off + self.dst_sz).max(self.src + self.src_sz);
            let span = IntraPos { off, ..self.dst }.project(rows, width, end - off)?;
            let dst = span.shifted(self.dst.off - off);
            return Some(Self { dst, src: span.off + (self.src - off), ..self });
        }
        // A direct view can have a fixed source or an enclosing source range.
        let (lo, hi) = rows.clip(width, IntraPos::fixed(self.src), self.src_sz)?;
        let dst = self.dst.project(rows.subset(lo, hi), width, self.dst_sz)?;
        let src = self.src.saturating_sub(rows.off + hi);
        let end = width.min(self.src + self.src_sz - (rows.off + lo));
        Some(Self { dst, src, src_sz: end - src, ..self })
    }

    pub(super) fn swapped(self, a: usize, sz: usize, b: usize, len: usize) -> Option<Self> {
        let (lo, hi) = self.dst.clip(self.dst_sz, IntraPos::fixed(a), sz)?;
        let src = if self.dst.paired { self.src + lo } else { self.src };
        let src_sz = if self.dst.paired { self.src_sz + hi - lo } else { self.src_sz };
        Some(Self { dst: IntraPos { tags: self.dst.tags, ..IntraPos::fixed(b) }, dst_sz: len, src, src_sz, ..self })
    }
}

impl IntraPlace {
    pub(in super::super) fn pos(self, offset: usize, paired: bool) -> IntraPos {
        IntraPos::fixed(self.off + offset).repeated(self, 0, paired)
    }

    pub(super) fn transfer(self, ib: &IntraBorrow, shift: usize, elem: usize, out: &mut IntraBorrow) {
        let rows = self.pos(0, false);
        let width = self.sz - self.spread;
        for &e in &ib.edges {
            if e.elem == self.elem && let Some(edge) = e.project(rows, width) {
                out.add_edge(IntraEdge { dst: edge.dst.shifted(shift), src: edge.src + shift, elem, ..edge });
            }
        }
        for &iv in &ib.invalid {
            if iv.elem == self.elem && let Some(dst) = iv.dst.project(rows, width, iv.dst_sz) {
                out.add_inv(IntraInv { dst: dst.shifted(shift), elem, ..iv });
            }
        }
    }

    pub(super) fn write(self, ib: &mut IntraBorrow, xfer: &IntraBorrow, delta: usize) {
        for mut e in xfer.edges.iter().copied() {
            if e.elem == self.elem {
                let paired = e.dst.spread == 0 || e.dst.paired;
                e.dst = e.dst.repeated(self, delta, paired);
                e.src += delta;
                if !paired { e.src_sz += self.spread; }
            } else {
                e.elem += delta;
            }
            ib.add_edge(e);
        }
        for mut iv in xfer.invalid.iter().copied() {
            if iv.elem == self.elem {
                iv.dst = iv.dst.repeated(self, delta, false);
            } else {
                iv.elem += delta;
            }
            ib.add_inv(iv);
        }
    }
}

// Enum variants share byte offsets. Encode nested tags from the inside out,
// using the number of variants at each level as its radix. Zero accepts
// any tag, so losing deeper tags on overflow only broadens the projection.
impl IntraPos {
    fn push_tag(&mut self, tag: u32, count: u32) {
        self.tags = self.tags.checked_mul(count).and_then(|n| n.checked_add(tag + 1)).unwrap_or(tag + 1);
    }

    fn select_tag(&mut self, tag: u32, count: u32) -> bool {
        if self.tags == 0 { return true; }
        let n = self.tags - 1;
        self.tags = n / count;
        n % count == tag
    }
}

impl IntraBorrow {
    pub(super) fn add_payload(&mut self, mut input: Self, tag: u32, count: u32) {
        for e in &mut input.edges { e.dst.push_tag(tag, count); }
        for iv in &mut input.invalid { iv.dst.push_tag(tag, count); }
        self.union_from(&input);
    }

    pub(in super::super::super) fn bind_payload(
        &self, st: &mut State, vid: VarId, off: usize, sz: usize, tag: u32, count: u32,
    ) {
        let field = IntraPlace { vid, off, sz, elem: 0, slots: 1, spread: 0, stride: 0, expanded: 0 };
        let mut out = Self::default();
        field.transfer(self, 0, 0, &mut out);
        // Indirect locations encode the containing field offset plus one.
        let inside = |elem| off < elem && elem - off <= sz;
        for &e in &self.edges {
            if inside(e.elem) { out.add_edge(IntraEdge { elem: e.elem - off, ..e }); }
        }
        for &iv in &self.invalid {
            if inside(iv.elem) { out.add_inv(IntraInv { elem: iv.elem - off, ..iv }); }
        }
        out.edges.retain_mut(|e| e.dst.select_tag(tag, count));
        out.invalid.retain_mut(|iv| iv.dst.select_tag(tag, count));
        if !out.is_empty() { st.intra.entry(vid).and_modify(|x| x.union_from(&out)).or_insert(out); }
    }
}

impl Checker<'_> {
    pub(in super::super::super) fn intra_match_input(
        &self, arena: &Arena, scrut: ExprId, sum: &SafetySummaries, sc: &SCtx, st: &State,
    ) -> IntraBorrow {
        let mut input = IntraBorrow::default();
        let base = peel_casts(arena, scrut);
        let id = if let Expr::AddrOf(p) = *arena.get_expr(base).0 { p } else { base };
        if let Expr::Ident(n) = arena.get_expr(id).0 && self.is_local_expr(id)
            && let Some(v) = sc.lookup(n) && self.expr_ty[id.0 as usize] != NO_TY
            && matches!(self.types.get(self.expr_ty[id.0 as usize]), Ty::Ptr { .. })
        {
            for b in self.intra_bases(v, st) {
                if let Some(ib) = st.intra.get(&b) { input.union_from(ib); }
            }
        } else {
            self.collect_transferred_intra(arena, id, 0, None, sum, sc, st, &mut input, 0);
        }
        input
    }
}
