//! Local-slot liveness at Safety CFG block exits.
use super::*;
use crate::check::scfg::args;

pub(super) struct Live {
    width: usize,
    outgoing: Vec<u64>,
    borrowed: Vec<u64>,
}
fn live_bit(key: u64) -> (usize, u64) {
    let id = (key & 0x00ff_ffff) as usize;
    (id / 64, 1 << (id % 64))
}
fn live_mark(row: &mut [u64], key: u64) {
    if root_kind(key) == SC_ROOT_LOCAL {
        let (i, mask) = live_bit(key);
        if let Some(word) = row.get_mut(i) {
            *word |= mask;
        }
    }
}
fn borrows_slot(c: &Checked, cfg: &Scfg, facts: &Facts, op: ScfgOp) -> bool {
    if !matches!(op.kind, SC_BORROW | SC_COPY) {
        return false;
    }
    let Some(p) = cfg
        .places
        .get(op.place as usize)
        .filter(|p| p.root_kind == SC_ROOT_LOCAL)
    else {
        return false;
    };
    if op.kind == SC_BORROW {
        return true;
    }
    if !c
        .expr_ty
        .get(&ExprId(op.origin_expr))
        .is_some_and(|&ty| matches!(c.types.get(ty), Ty::Ptr { .. }))
    {
        return false;
    }
    if op.flags != 0 || op.subkind != 0 || p.projection_len == 0 {
        return true;
    }
    let Some(path) = cfg
        .projections
        .get(p.projection_start as usize..)
        .and_then(|steps| steps.get(..p.projection_len as usize))
    else {
        return true;
    };
    // Ordinary inline fields copy the pointer value without borrowing its slot.
    let mut id = ExprId(op.origin_expr);
    for step in path.iter().rev() {
        if step.kind != SC_PROJ_FIELD
            || step.origin_expr != id.0
            || !matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..)))
        {
            return true;
        }
        let Expr::Field { base, .. } = *c.program.arena.get_expr(id).0 else {
            return true;
        };
        let ty = c.ty_of(base);
        if !matches!(c.types.get(ty), Ty::Struct(_)) || facts.owns(ty) {
            return true;
        }
        id = base;
    }
    !matches!(
        (c.program.arena.get_expr(id).0, c.expr_res.get(&id)),
        (Expr::Ident(_), Some(ExprRes::Local(_)))
    )
}
impl Live {
    pub(super) fn new(c: &Checked, cfg: &Scfg, facts: &Facts, blocks: &[Vec<usize>], order: &[usize]) -> Self {
        let width = cfg
            .places
            .iter()
            .filter(|p| p.root_kind == SC_ROOT_LOCAL)
            .map(|p| p.root as usize / 64 + 1)
            .max()
            .unwrap_or(0);
        if order.len() < 2 || width == 0 || width > cfg.ops.len().saturating_mul(4) / blocks.len() {
            return Self {
                width: 0,
                outgoing: Vec::new(),
                borrowed: Vec::new(),
            };
        }
        let mut incoming = vec![0; width * blocks.len()];
        let mut killed = vec![0; incoming.len()];
        let mut outgoing = vec![0; incoming.len()];
        let mut borrowed = vec![0; width];
        for &b in order {
            let before = &mut incoming[b * width..(b + 1) * width];
            let defs = &mut killed[b * width..(b + 1) * width];
            for &i in blocks[b].iter().rev() {
                let op = cfg.ops[i];
                if borrows_slot(c, cfg, facts, op) {
                    live_mark(&mut borrowed, root_key(cfg, op.place));
                }
                if let Some(p) = cfg.places.get(op.dst as usize).filter(|p| p.root_kind == SC_ROOT_LOCAL) {
                    let (j, mask) = live_bit(root_key(cfg, op.dst));
                    if op.kind == SC_ASSIGN && op.subkind <= 1 && op.src != SC_NO && p.projection_len == 0 {
                        defs[j] |= mask;
                        before[j] &= !mask;
                    } else {
                        live_mark(before, root_key(cfg, op.dst));
                    }
                }
                live_mark(before, root_key(cfg, op.src));
                if op.place != op.dst {
                    live_mark(before, root_key(cfg, op.place));
                }
                if op.kind == SC_CALL || (op.kind == SC_UNINIT && op.subkind == SC_UNINIT_WRITE) {
                    for &pid in cfg.values.iter().skip(op.aux as usize).take(op.target as usize) {
                        live_mark(before, root_key(cfg, pid));
                    }
                }
                if op.kind == SC_CALL {
                    if op.subkind == 5 {
                        live_mark(before, root_key(cfg, op.aux));
                    }
                    for arg in args::actual_args(c, op.origin_expr).take(op.target as usize) {
                        live_mark(before, alias::expr_key(c, cfg, arg.expr, 0));
                    }
                }
            }
        }
        loop {
            let mut changed = false;
            for &b in order {
                let Some(op) = cfg.ops.get(cfg.blocks[b].terminator_op as usize) else {
                    continue;
                };
                if op.kind != SC_EXIT || op.subkind != SC_BRANCH {
                    continue;
                }
                for t in [op.target, op.target2] {
                    if t as usize >= blocks.len() {
                        continue;
                    }
                    for k in 0..width {
                        let i = b * width + k;
                        outgoing[i] |= incoming[t as usize * width + k];
                        let live = outgoing[i] & !killed[i];
                        changed |= live & !incoming[i] != 0;
                        incoming[i] |= live;
                    }
                }
            }
            if !changed {
                break;
            }
        }
        Self {
            width,
            outgoing,
            borrowed,
        }
    }
    pub(super) fn dead(&self, block: usize, key: u64) -> bool {
        if self.width == 0 || root_kind(key) != SC_ROOT_LOCAL {
            return false;
        }
        let (i, mask) = live_bit(key);
        i < self.width && (self.outgoing[block * self.width + i] | self.borrowed[i]) & mask == 0
    }
}
