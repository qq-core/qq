//! Recover the owner behind an indexed loan on a pointer input.
use super::*;
use crate::types::TyId;

struct Path {
    ty: TyId,
    owner: TyId,
    indirect: bool,
}

// Every tag step removes one field. A pointer starts a new storage path,
// even when the remainder looks like an inline sibling of the old path.
fn project(c: &Checked, ty: TyId, tag: u64) -> Option<Path> {
    if tag == 0 {
        let Ty::Ptr { inner, .. } = *c.types.get(ty) else { return None };
        return Some(Path { ty: inner, owner: inner, indirect: false });
    }
    let mut path = project(c, ty, parent_tag(tag))?;
    if let Ty::Ptr { inner, .. } = *c.types.get(path.ty) {
        path.owner = inner;
        path.ty = inner;
        path.indirect = true;
    }
    let Ty::Struct(sid) = *c.types.get(path.ty) else { return None };
    path.ty = c.types.structs[sid.0 as usize].fields.get(last_field(tag) as usize)?.ty;
    Some(path)
}

fn input(c: &Checked, cfg: &Scfg, key: u64) -> Option<Path> {
    if root_kind(key) != SC_ROOT_PARAM || key & (1 << 52) != 0 || field_tag(key) == 0 { return None; }
    let i = (key as usize & 0x00ff_ffff).checked_sub(1)?;
    let ty = cfg.function(c)?.params.get(i)?.1;
    project(c, ty, field_tag(key))
}

pub(super) fn store(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, target: u64) {
    if root_kind(target) != SC_ROOT_PARAM || st.deps.is_empty() { return; }
    let p = cfg.places[op.dst as usize];
    if p.projection_len == 0 || cfg.projections[(p.projection_start + p.projection_len - 1) as usize].kind != SC_PROJ_INDEX { return; }
    let Some(write) = input(c, cfg, target) else { return };
    let Some((_, false, elem)) = c.vec_buf_elem(write.ty) else { return };
    if !matches!(c.types.get(elem), Ty::Struct(_)) { return; }
    for d in &mut st.deps {
        if d.generation != 0 || !d.physical() || d.address || d.kind != 1 || overlap(target, d.target) { continue; }
        let Some(read) = input(c, cfg, d.target) else { continue };
        if read.owner != write.owner || read.ty != write.ty { continue; }
        if root_only(d.target) == root_only(target) && !read.indirect && !write.indirect { continue; }
        d.invalidate(st.current_op);
        let _ = add_event(&mut st.inval, root_only(d.target), op.span);
    }
}
