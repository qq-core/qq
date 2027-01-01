//! Follow selected vector fields to the storage a receiver can mutate.
use super::*;

pub(super) fn parameter_field(key: u64) -> bool {
    root_kind(key) == SC_ROOT_PARAM && (1..=31).contains(&field_tag(key)) && key & (1 << 52) == 0
}

pub(super) fn direct_vector_field(c: &Checked, key: u64, ty: crate::types::TyId) -> bool {
    parameter_field(key) && c.vec_buf_elem(ty).is_some_and(|(sid, ptr, _)| !ptr && c.types.structs[sid.0 as usize].generic_origin.is_some())
}

// Only a unique receiver replaces the contents of the entire vector.
pub(super) fn cleared_vector(c: &Checked, cfg: &Scfg, st: &State, key: u64, id: ExprId) -> bool {
    match c.program.arena.get_expr(id).0 {
        Expr::Ident(_) => key == root_only(key) && root_kind(key) == SC_ROOT_LOCAL,
        Expr::Field { base, .. } => direct_vector_field(c, key, c.ty_of(id))
            && copy::incoming_parameter(c, cfg, st, *base, root_only(key)),
        _ => false,
    }
}

// A field can supply another field without becoming the receiver itself.
// Keep the complete key set for external storage, chains and ambiguous paths.
pub(super) fn incoming_fields(c: &Checked, cfg: &Scfg, st: &State, id: ExprId, root: u64, writes: u64) -> bool {
    if st.saturated || !copy::incoming_parameter(c, cfg, st, id, root) { return false; }
    let (mut stores, mut sources) = (0, 0);
    for d in &st.deps {
        if !d.physical() || root_only(d.place) != root { continue; }
        if root_only(d.target) != root || (d.place | d.target) & (1 << 52) != 0 { return false; }
        let (dst, src) = (first_field_bit(d.place), first_field_bit(d.target));
        if dst == 0 || src == 0 { return false; }
        stores |= dst;
        sources |= src;
    }
    stores & (sources | writes) == 0
}

pub(super) fn inline_fields(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, mut id: ExprId,
                            key: u64, (fid, fields): (u32, u64)) -> bool {
    let root = root_only(key);
    if key & (1 << 52) != 0 || root_kind(root) != SC_ROOT_PARAM { return false; }
    while let Expr::Field { base, .. } = c.program.arena.get_expr(id).0 {
        if !matches!(c.types.get(c.ty_of(id)), Ty::Struct(_)) { return false; }
        id = *base;
    }
    let Some(sid) = c.fns[fid as usize].recv else { return false };
    let record = &c.types.structs[sid.0 as usize];
    let mut bits = fields;
    while bits != 0 {
        let i = bits.trailing_zeros() as usize;
        if record.fields.get(i).is_none_or(|f| facts.escape(f.ty)) { return false; }
        bits &= bits - 1;
    }
    incoming_fields(c, cfg, st, id, root, if key == root { fields } else { first_field_bit(key) })
}

pub(super) fn mutate_fields(c: &Checked, st: &mut State, fid: u32, key: u64, [except, owner]: [u64; 2], span: ScfgSpan,
                            summary: &super::super::super::summary::FnSummary) {
    let receiver = c.fns[fid as usize].recv.map(|s| &c.types.structs[s.0 as usize]);
    let arena = summary.reset_p & 1 != 0;
    let mut fields = summary.mut_self_fmask;
    while fields != 0 {
        let i = fields.trailing_zeros() as usize;
        fields &= fields - 1;
        let field = compose_field(key, i as u64);
        st.inval_receiver(field, except, [u64::MAX, owner], span, arena, &[]);
        // A Vec or Buf pointer stays valid when its backing storage changes.
        // Follow only this field's addresses, then invalidate loans of ptr.
        let Some(slot) = receiver.and_then(|r| r.fields.get(i)) else { continue };
        if !c.vec_buf_elem(slot.ty).is_some_and(|(_, pointer, _)| pointer) { continue; }
        for j in 0..st.deps.len() {
            let d = st.deps[j];
            if d.place == field && d.physical() && d.address {
                st.inval_except(compose_field(d.target, 0), field, span, arena);
            }
        }
    }
}
