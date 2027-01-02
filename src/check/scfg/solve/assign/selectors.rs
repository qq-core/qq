//! Resolve writable storage behind pointer fields and array elements.
use super::*;

// A load consumes the current pointer slots. Only the last set of keys is writable.
pub(in super::super) fn selection(
    c: &Checked, cfg: &Scfg, deps: &[Dep], dst: u32, closing: bool, indirect: bool,
) -> Option<(Vec<u64>, usize, bool)> {
    select(c, cfg, deps, dst, closing, indirect, Target::Owner)
}

enum Target { Owner, Scalar, Contract(usize) }

// The last pointer load selects the storage. Inline fields and array elements still belong to it.
pub(in super::super) fn contract_selection(
    c: &Checked, cfg: &Scfg, deps: &[Dep], dst: u32,
) -> Option<(Vec<u64>, usize, Option<crate::types::TyId>)> {
    let p = cfg.places.get(dst as usize)?;
    let path = &cfg.projections[p.projection_start as usize..][..p.projection_len as usize];
    let mut n = path.len();
    let mut store = None;
    for (i, pr) in path.iter().enumerate().rev() {
        let (ex, _) = c.program.arena.exprs.get(pr.origin_expr as usize)?;
        let ty = match (pr.kind, ex) {
            (SC_PROJ_DEREF, Expr::Deref(_)) => c.ty_of(ExprId(pr.origin_expr)),
            (SC_PROJ_FIELD, Expr::Field { base, .. }) => {
                let Ty::Ptr { inner, .. } = *c.types.get(c.ty_of(*base)) else { continue };
                inner
            }
            (SC_PROJ_FIELD, _) => continue,
            (SC_PROJ_INDEX, Expr::Index { base, .. }) => match *c.types.get(c.ty_of(*base)) {
                Ty::Array { .. } => { n = i; continue; }
                Ty::Slice { inner, .. } => inner,
                _ => return None,
            },
            _ => return None,
        };
        n = i;
        store = Some(ty);
        break;
    }
    let (keys, first, _) = select(c, cfg, deps, dst, true, store.is_some(), Target::Contract(n))?;
    Some((keys, first, store))
}

fn select(
    c: &Checked, cfg: &Scfg, deps: &[Dep], dst: u32, closing: bool, indirect: bool, target: Target,
) -> Option<(Vec<u64>, usize, bool)> {
    let p = cfg.places.get(dst as usize)?;
    let mut keys = vec![root_key(cfg, dst)];
    let (mut first, mut definite) = (0, true);
    let projections = &cfg.projections[p.projection_start as usize..(p.projection_start + p.projection_len) as usize];
    let projections = if let Target::Contract(n) = target { &projections[..n] } else { projections };
    let load = ScfgProjection { kind: SC_PROJ_DEREF, value: 0, origin_expr: SC_NO };
    for (i, pr) in projections.iter().chain(indirect.then_some(&load)).enumerate() {
        // A scalar element write changes this vector field without replacing its storage.
        if matches!(target, Target::Scalar) && i + 1 == projections.len() && pr.kind == SC_PROJ_INDEX
            && let Some((Expr::Index { base, .. }, _)) = c.program.arena.exprs.get(pr.origin_expr as usize)
            && c.vec_buf_elem(c.ty_of(*base)).is_some_and(|(_, ptr, elem)| !ptr && is_scalar_ty(c, elem)) {
            return Some((keys, first, false));
        }
        if !matches!(pr.kind, SC_PROJ_DEREF | SC_PROJ_FIELD) { return None; }
        let with = matches!(c.expr_res.get(&ExprId(pr.origin_expr)), Some(ExprRes::WithField(..)));
        let pointer = matches!(c.program.arena.exprs.get(pr.origin_expr as usize),
            Some((Expr::Field { base, .. }, _)) if matches!(c.types.get(c.ty_of(*base)), Ty::Ptr { .. }));
        if with || pointer || pr.kind == SC_PROJ_DEREF {
            let end = keys.len();
            for j in first..end {
                let key = keys[j];
                let (mut count, mut conditional) = (0, false);
                for d in deps.iter().filter(|d| d.place == key && d.physical()) {
                    // A close needs all possible owners. Only stores need an exact address.
                    if d.storage.is_some() || d.kind > 2 || d.target & (1 << 52) != 0 { return None; }
                    if !closing && (d.generation != 0 || !d.address && (!with || d.kind == 1)) { return None; }
                    count += 1;
                    conditional |= d.conditional;
                    if !keys[end..].contains(&d.target) { keys.push(d.target); }
                }
                // A pointer parameter may have been rebound on just one branch.
                if count == 0 || conditional && count == 1 {
                    if !matches!(root_kind(key), SC_ROOT_PARAM | SC_ROOT_GLOBAL) { return None; }
                    if !keys[end..].contains(&key) { keys.push(key); }
                }
                definite &= !conditional && count == 1;
            }
            first = end;
        }
        if pr.kind == SC_PROJ_FIELD {
            for key in &mut keys[first..] {
                *key = compose_field(*key, pr.value.into());
                if *key & (1 << 52) != 0 { return None; }
            }
        }
    }
    Some((keys, first, definite))
}

// Scalar writes expire loans of the selected field while retaining the owner's lifetime.
// The pointer slots loaded to reach it remain usable through the write.
pub(in super::super) fn scalar_fields(
    c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp,
) -> bool {
    if !st.deps.iter().any(|d| d.kind != 3 && field_tag(d.target) != 0) { return false; }
    let Some((keys, first, definite)) = select(c, cfg, &st.deps, op.dst, false, false, Target::Scalar)
        else { return false };
    let (loaded, targets) = keys.split_at(first);
    if targets.iter().any(|&key| field_tag(key) == 0) { return false; }
    if !targets.iter().any(|&key| st.deps.iter().any(|d| d.kind != 3 && field_tag(d.target) != 0
        && root_only(d.target) == root_only(key))) { return false; }
    for &target in targets {
        if first > 0 && definite && op.subkind <= 1 { st.clear_deps(target); }
        let mut hit = false;
        for d in &mut st.deps {
            let wildcard = d.target & (1 << 52) != 0 && root_only(d.target) == root_only(target);
            if d.kind == 3 || (!wildcard && d.target != target) || loaded.contains(&d.place) { continue; }
            d.invalidate(st.current_op);
            hit = true;
        }
        if hit { let _ = add_event(&mut st.inval, root_only(target), op.span); }
    }
    true
}
