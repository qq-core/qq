//! Consume a checked string table load through the present arm of a local default.
use super::*;

fn value_copy(op: &ScfgOp, block: u32, origin: u32) -> bool {
    op.block == block
        && op.origin_expr == origin
        && op.kind == SC_COPY
        && op.subkind == 0
        && op.flags == 0
        && op.place == SC_NO
        && op.aux == 0
        && op.target == 0
        && op.target2 == 0
}

fn goes_to(op: &ScfgOp, block: u32, origin: u32, join: u32) -> bool {
    op.block == block
        && op.origin_expr == origin
        && op.kind == SC_EXIT
        && op.subkind == SC_BRANCH
        && op.flags == 0
        && op.dst == SC_NO
        && op.src == SC_NO
        && op.place == SC_NO
        && op.aux == SC_NO
        && op.target == join
        && op.target2 == join
}

// Lowering creates fresh arm and join blocks in this order. A fallback that
// splits control flow needs a separate proof of the first joined consumer.
pub(super) fn default_consumer<'a>(
    c: &Checked,
    cfg: &'a Scfg,
    current: u32,
    load: ScfgOp,
) -> Option<&'a ScfgOp> {
    let place = cfg.places.get(load.dst as usize)?;
    if place.root_kind != SC_ROOT_TEMP || place.projection_len != 0 {
        return None;
    }
    let i = current as usize;
    let probe = cfg.ops.get(i)?;
    let origin = probe.origin_expr;
    if probe.block != load.block
        || probe.kind != SC_EXIT
        || probe.subkind != SC_BRANCH
        || probe.flags != 0
        || probe.src != load.dst
        || probe.dst != SC_NO
        || probe.place != SC_NO
        || probe.aux != 0
        || probe.target == probe.target2
    {
        return None;
    }
    let (Expr::Coalesce { lhs, .. }, _) = c.program.arena.exprs.get(origin as usize)? else {
        return None;
    };
    if lhs.0 != load.origin_expr || c.ty_of(ExprId(origin)) != c.types.str_ {
        return None;
    }

    let yes = cfg.blocks.get(probe.target as usize)?;
    let no = cfg.blocks.get(probe.target2 as usize)?;
    if yes.incoming as usize != i + 1
        || no.incoming as usize != i + 1
        || yes.op_count != 2
        || yes.terminator_op as usize != i + 2
    {
        return None;
    }
    let present = cfg.ops.get(i + 1)?;
    if !value_copy(present, probe.target, origin)
        || present.src != load.dst
        || present.dst == load.dst
    {
        return None;
    }
    let result = cfg.places.get(present.dst as usize)?;
    if result.root_kind != SC_ROOT_TEMP || result.projection_len != 0 {
        return None;
    }

    let absent_exit = no.terminator_op as usize;
    if absent_exit < i + 4 || no.op_count as usize != absent_exit - (i + 2) {
        return None;
    }
    if cfg.ops.get(i + 3)?.block != probe.target2 {
        return None;
    }
    let absent = cfg.ops.get(absent_exit - 1)?;
    if !value_copy(absent, probe.target2, origin)
        || absent.dst != present.dst
        || absent.src == load.dst
        || absent.src == present.dst
        || absent.src as usize >= cfg.places.len()
    {
        return None;
    }
    let yes_exit = cfg.ops.get(i + 2)?;
    let join = yes_exit.target;
    if join == probe.block
        || join == probe.target
        || join == probe.target2
        || cfg.blocks.get(join as usize)?.incoming != SC_NO
        || !goes_to(yes_exit, probe.target, origin, join)
        || !goes_to(cfg.ops.get(absent_exit)?, probe.target2, origin, join)
    {
        return None;
    }

    let next = cfg.ops.get(absent_exit + 1)?;
    (next.block == join && next.src == present.dst && next.origin_expr == origin).then_some(next)
}
