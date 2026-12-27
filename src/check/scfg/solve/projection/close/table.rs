//! Recover a single close receiver from local arrays and slices in the entry block.
use super::*;
use crate::types::TyId;

// Bound the work per indexed close in generated and heavily unrolled functions.
const MAX_OPS: usize = 128;

#[derive(Clone, Copy)]
struct View {
    array: u64,
    start: u64,
    len: u64,
}

struct Binding {
    local: u64,
    view: View,
    literal: Option<ExprId>,
}

struct Write {
    array: u64,
    index: u64,
    value: ExprId,
}

fn local(c: &Checked, cfg: &Scfg, id: ExprId) -> Option<u64> {
    if !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) {
        return None;
    }
    let place = *cfg.expr_places.get(&id.0)?;
    let key = root_key(cfg, place);
    (root_kind(key) == SC_ROOT_LOCAL).then_some(key)
}

fn number(c: &Checked, id: ExprId) -> Option<u64> {
    match *c.program.arena.get_expr(id).0 { Expr::Int(value) => Some(value), _ => None }
}

fn view(c: &Checked, cfg: &Scfg, bindings: &[Binding], id: ExprId, elem: TyId) -> Option<View> {
    let key = local(c, cfg, id)?;
    let b = bindings.iter().find(|b| b.local == key)?;
    match *c.types.get(c.ty_of(id)) {
        Ty::Array { inner, len } if elem == inner && b.literal.is_some() && len == b.view.len => Some(b.view),
        Ty::Slice { inner, .. } if elem == inner && b.literal.is_none() => Some(b.view),
        _ => None,
    }
}

fn binding(c: &Checked, cfg: &Scfg, bindings: &[Binding], dst: u64, id: ExprId, elem: TyId) -> Option<Binding> {
    let expr = c.program.arena.get_expr(id).0;
    let ty = c.types.get(c.ty_of(id));
    let (v, literal) = match (expr, ty) {
        (Expr::ArrayLit(items), Ty::Array { inner, len }) if elem == *inner && *len == items.len() as u64 => {
            (View { array: dst, start: 0, len: *len }, Some(id))
        }
        (Expr::Ident(_), Ty::Slice { inner, .. }) if elem == *inner => (view(c, cfg, bindings, id, elem)?, None),
        (Expr::Slice { base, start, end }, Ty::Slice { inner, .. }) if elem == *inner => {
            let v = view(c, cfg, bindings, *base, elem)?;
            let start = match start { Some(id) => number(c, *id)?, None => 0 };
            let end = match end { Some(id) => number(c, *id)?, None => v.len };
            if start > end || end > v.len { return None; }
            (View { start: v.start + start, len: end - start, ..v }, None)
        }
        _ => return None,
    };
    Some(Binding { local: dst, view: v, literal })
}

fn index(c: &Checked, cfg: &Scfg, pid: u32) -> Option<(ExprId, ExprId, u64)> {
    let p = cfg.places.get(pid as usize)?;
    if p.root_kind != SC_ROOT_LOCAL || p.projection_len != 1 { return None; }
    let pr = cfg.projections.get(p.projection_start as usize)?;
    if pr.kind != SC_PROJ_INDEX { return None; }
    let id = ExprId(pr.origin_expr);
    let (Expr::Index { base, idx, .. }, _) = c.program.arena.exprs.get(id.0 as usize)? else { return None };
    if idx.0 != pr.value || local(c, cfg, *base)? != root_key(cfg, pid) { return None; }
    Some((id, *base, number(c, *idx)?))
}

fn clear(bindings: &mut Vec<Binding>, writes: &mut Vec<Write>, key: u64) {
    bindings.retain(|b| b.local != key && b.view.array != key);
    writes.retain(|w| w.array != key);
}

fn slot(c: &Checked, cfg: &Scfg, ops: &[ScfgOp], base: ExprId, at: u64, elem: TyId) -> Option<ExprId> {
    let mut bindings = Vec::new();
    let mut writes = Vec::new();
    for &op in ops {
        if op.block != cfg.entry { return None; }
        match op.kind {
            SC_COPY | SC_BORROW if op.dst == SC_NO || root_kind(root_key(cfg, op.dst)) == SC_ROOT_TEMP => {}
            SC_CHECK_SEND | SC_CHECK_CLOSURE_RETURN => {}
            SC_ASSIGN | SC_MOVE => {
                // A replacement or discard can run a close body.
                if op.kind == SC_MOVE {
                    if op.target != 0 && op.target != SC_NO { return None; }
                    if let Some(src) = cfg.places.get(op.src as usize) && src.root_kind == SC_ROOT_LOCAL {
                        if src.projection_len != 0 { return None; }
                        clear(&mut bindings, &mut writes, root_key(cfg, op.src));
                    }
                }
                let dst = cfg.places.get(op.dst as usize)?;
                if dst.root_kind == SC_ROOT_TEMP {
                    if dst.projection_len != 0 { return None; }
                    continue;
                }
                if dst.root_kind != SC_ROOT_LOCAL { return None; }
                let value = ExprId(op.origin_expr);
                if dst.projection_len == 0 {
                    let key = root_key(cfg, op.dst);
                    let b = if op.kind == SC_ASSIGN && op.subkind == 1 && op.flags == 0
                        && op.origin_expr != SC_NO {
                        binding(c, cfg, &bindings, key, value, elem)
                    } else { None };
                    clear(&mut bindings, &mut writes, key);
                    bindings.extend(b);
                } else {
                    if op.kind != SC_ASSIGN || op.subkind != 1 || op.flags != 0 || op.origin_expr == SC_NO {
                        return None;
                    }
                    let (_, base, at) = index(c, cfg, op.dst)?;
                    let v = view(c, cfg, &bindings, base, elem)?;
                    if at >= v.len { return None; }
                    writes.push(Write { array: v.array, index: v.start + at, value });
                }
            }
            _ => return None,
        }
    }
    let v = view(c, cfg, &bindings, base, elem)?;
    if at >= v.len { return None; }
    let at = v.start + at;
    let literal = bindings.iter().find(|b| b.local == v.array)?.literal?;
    if let Some(w) = writes.iter().rev().find(|w| w.array == v.array && w.index == at) {
        return Some(w.value);
    }
    let Expr::ArrayLit(items) = c.program.arena.get_expr(literal).0 else { return None };
    items.get(at as usize).copied()
}

pub(super) fn owner(c: &Checked, cfg: &Scfg, current_op: u32, op: ScfgOp, subject: ExprId) -> Option<u64> {
    if op.block != cfg.entry || current_op == 0 || current_op as usize > MAX_OPS { return None; }
    let (id, base, at) = index(c, cfg, op.place)?;
    if id != subject { return None; }
    let elem = match *c.types.get(c.ty_of(base)) {
        Ty::Array { inner, .. } | Ty::Slice { inner, .. } => inner,
        _ => return None,
    };
    if c.ty_of(subject) != elem { return None; }
    let Ty::Ptr { inner, is_const: false } = *c.types.get(elem) else { return None };
    if !matches!(c.types.get(inner), Ty::Struct(_) | Ty::Enum(_)) { return None; }
    let ops = cfg.ops.get(..current_op as usize - 1)?;
    let value = slot(c, cfg, ops, base, at, elem)?;
    let Expr::AddrOf(target) = *c.program.arena.get_expr(value).0 else { return None };
    if c.ty_of(target) != inner { return None; }
    local(c, cfg, target)
}
