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
