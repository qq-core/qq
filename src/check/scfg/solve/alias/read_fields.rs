//! Fields a direct call or borrowed closure can reach through a record.
use super::super::super::summary::call_summary;
use super::*;
use crate::ast::{Stmt, StmtId};
use crate::check::FnSig;
use crate::types::{Effects, StructId, TyId};

fn plain(c: &Checked, facts: &Facts, ty: TyId) -> bool {
    (ty.0 as usize) < c.types.tys.len()
        && ty != c.types.error
        && !facts.escape(ty)
        && !facts.owns(ty)
        && !facts.moves(ty)
}

fn body<'a>(c: &'a Checked, facts: &Facts, sig: &FnSig, args: usize) -> Option<&'a [StmtId]> {
    if args != sig.params.len()
        || sig.recv_enum.is_some()
        || sig.has_trust
        || sig.has_arena_trust
        || sig.fallible
        || sig.effective_effects().0 & !(Effects::ALLOC.0 | Effects::DIV.0) != 0
        || !plain(c, facts, sig.ret)
        || sig.params.iter().any(|p| p.2)
        || sig.defaults.iter().any(Option::is_some)
    {
        return None;
    }
    let (fid, _, req, ens, stmts) = c.fn_bodies.get(sig.id.0 as usize)?;
    (*fid == sig.id && req.is_empty() && ens.is_empty() && !stmts.is_empty()).then_some(stmts)
}

pub(super) fn mask(
    c: &Checked,
    facts: &Facts,
    sum: &Summary,
    call: ExprId,
    read: &AliasPlace,
    write: &AliasPlace,
) -> Option<u64> {
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else {
        return None;
    };
    let sig = call_sig(c, *callee)?;
    if sig.recv.is_some() {
        return None;
    }
    let stmts = body(c, facts, sig, args.len())?;
    let actual = |p: &AliasPlace| {
        let a = actual_args(c, call.0).nth(p.group)?;
        let Expr::AddrOf(leaf) = *arena.get_expr(a.expr).0 else {
            return None;
        };
        (p.expr == Some(a.expr)).then_some((a.param?, leaf))
    };
    let ((r, leaf), (w, dst)) = actual(read).zip(actual(write))?;
    if r == w
        || sig
            .params
            .iter()
            .enumerate()
            .any(|(i, p)| i != r && i != w && !plain(c, facts, p.1))
    {
        return None;
    }
    let (name, ty, _) = sig.params.get(r)?;
    let Ty::Ptr { inner, is_const } = *c.types.get(*ty) else {
        return None;
    };
    if is_const == read.mutable {
        return None;
    }
    let Ty::Struct(sid) = *c.types.get(inner) else {
        return None;
    };
    if name == "_"
        || sig.params.iter().filter(|p| p.0 == *name).count() != 1
        || c.types.structs[sid.0 as usize].opaque
        || c.ty_of(leaf) != inner
        || !matches!(c.types.get(sig.params.get(w)?.1),
            Ty::Ptr { inner, is_const: false } if *inner == c.ty_of(dst))
    {
        return None;
    }
    let mut scan = Scan {
        c,
        facts,
        sum,
        formal: Some((name, *ty)),
        capture: None,
        record: Some((sid, *ty)),
        fields: 0,
        remaining: 128,
    };
    scan.block(stmts).then_some(scan.fields)
}

struct Scan<'a> {
    c: &'a Checked,
    facts: &'a Facts,
    sum: &'a Summary,
    formal: Option<(&'a str, TyId)>,
    capture: Option<usize>, // Both absent while walking a method receiver.
    record: Option<(StructId, TyId)>,
    fields: u64,
    remaining: usize,
}

impl Scan<'_> {
    fn block(&mut self, stmts: &[StmtId]) -> bool {
        if stmts.len() > self.remaining {
            return false;
        }
        self.remaining -= stmts.len();
        stmts
            .iter()
            .all(|&s| match self.c.program.arena.get_stmt(s).0 {
                Stmt::Expr(e) | Stmt::Return(Some(e)) => self.expr(*e),
                Stmt::Return(None) => true,
                Stmt::IncDec { target, .. } => self.expr(*target),
                Stmt::Assign { target, value, .. } => self.expr(*target) && self.expr(*value),
                Stmt::DeclVar { name, value, .. } => {
                    // Stage 0 resolves locals by name. Keep shadowing conservative in both stages.
                    !self.formal.is_some_and(|(n, _)| n == name)
                        && value.is_none_or(|e| self.expr(e))
                }
                Stmt::If {
                    cond_bind: None,
                    cond,
                    then_body,
                    elifs,
                    else_body,
                } => self.branches(*cond, then_body, elifs, else_body),
                _ => false,
            })
    }

    fn branches(
        &mut self, cond: ExprId, yes: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)], no: &[StmtId],
    ) -> bool {
        self.expr(cond) && self.block(yes)
            && elifs.iter().all(|(bind, cond, stmts)| {
                bind.is_none() && self.expr(*cond) && self.block(stmts)
            })
            && self.block(no)
    }

    fn formal(&self, id: ExprId) -> bool {
        if let Some(slot) = self.capture {
            return matches!(self.c.expr_res.get(&id), Some(ExprRes::Capture(i, false)) if *i == slot);
        }
        self.formal.is_some_and(|(name, ty)| {
            self.c.ty_of(id) == ty
                && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(n)) if n == name)
        })
    }

    fn field(&mut self, sid: StructId, field: usize) -> bool {
        if self.record.is_none_or(|(s, _)| s != sid)
            || field >= 63
            || self.c.types.structs.get(sid.0 as usize).is_none_or(|s| field >= s.fields.len())
        {
            return false;
        }
        self.fields |= 1 << field;
        true
    }

    fn expr(&mut self, id: ExprId) -> bool {
        if self.remaining == 0 {
            return false;
        }
        self.remaining -= 1;
        let c = self.c;
        let arena = &c.program.arena;
        let res = c.expr_res.get(&id);
        // A resolved constant selection has no runtime receiver.
        if matches!(arena.get_expr(id).0, Expr::Ident(_) | Expr::Field { .. })
            && matches!(
                res,
                Some(
                    ExprRes::Const(_)
                        | ExprRes::FloatConst(_)
                        | ExprRes::ConstStr(_)
                        | ExprRes::TypeSize(_)
                        | ExprRes::TypeAlign(_)
                )
            )
        {
            return true;
        }
        match *arena.get_expr(id).0 {
            Expr::Int(_)
            | Expr::Float(_)
            | Expr::Char(_)
            | Expr::Bool(_)
            | Expr::Str(_)
            | Expr::None => true,
            Expr::Ident(_) => match res {
                Some(ExprRes::Local(_)) if self.capture.is_some() => true,
                Some(ExprRes::Capture(i, _)) => self.capture.is_some_and(|slot| *i != slot),
                Some(ExprRes::Local(name)) => {
                    self.formal.map_or(name != "self", |(n, _)| n != name)
                }
                Some(ExprRes::SelfField(sid, field)) if self.formal.is_none() && self.capture.is_none() => {
                    self.field(*sid, *field)
                }
                _ => false,
            },
            Expr::Field { base, .. } => {
                // The explicit dereference and implicit field dereference select the same record.
                let mut src = base;
                if let Expr::Deref(p) = *arena.get_expr(base).0 {
                    src = p;
                    if self.capture.is_some() && let Expr::Deref(q) = *arena.get_expr(p).0 { src = q; }
                }
                if self.formal(src) {
                    if self.capture.is_some() {
                        // Checked retains the type at the use site. Every use must agree.
                        let ty = c.ty_of(src);
                        let Some((sid, _)) = c.types.struct_id_of(c.ty_of(base)) else { return false };
                        if *self.record.get_or_insert((sid, ty)) != (sid, ty) { return false; }
                    }
                    matches!(res, Some(ExprRes::FieldAccess(sid, field)) if self.field(*sid, *field))
                } else {
                    self.expr(base)
                }
            }
            Expr::IfExpr { cond_bind: None, cond, ref then_body, ref elifs, ref else_body }
                if self.capture.is_some() => self.branches(cond, then_body, elifs, else_body),
            Expr::AddrOf(inner)
            | Expr::Deref(inner)
            | Expr::Unary { inner, .. }
            | Expr::Cast { inner, .. } => self.expr(inner),
            Expr::Binary { lhs, rhs, .. }
            | Expr::Index {
                base: lhs,
                idx: rhs,
                ..
            } => self.expr(lhs) && self.expr(rhs),
            Expr::StructLit { ref fields, .. } if plain(c, self.facts, c.ty_of(id)) => {
                fields.iter().all(|f| self.expr(f.value))
            }
            Expr::Call { callee, ref args, .. }
                if self.capture.is_some()
                    && matches!(c.expr_res.get(&callee), Some(ExprRes::Builtin(Builtin::Cast(_)))) =>
            {
                args.len() == 1 && is_scalar_ty(c, c.ty_of(args[0].value))
                    && is_scalar_ty(c, c.ty_of(id)) && self.expr(args[0].value)
            }
            Expr::Call {
                callee, ref args, ..
            } => self.call(id, callee, args.len()) && args.iter().all(|a| self.expr(a.value)),
            _ => false,
        }
    }

    fn call(&mut self, id: ExprId, callee: ExprId, args: usize) -> bool {
        let c = self.c;
        let Some(sig) = call_sig(c, callee) else {
            return false;
        };
        if sig.params.len() != args || sig.fallible {
            return false;
        }
        let cs = call_summary(c, self.sum, id.0);
        if cs.ret_all || cs.glob_all || cs.glob_p | cs.glob_mut | cs.invoke_p != 0 {
            return false;
        }
        match c.expr_res.get(&callee) {
            Some(ExprRes::Fn(_)) => sig.recv.is_none() && sig.recv_enum.is_none(),
            Some(ExprRes::MethodCall { recv, .. })
                if matches!(c.program.arena.get_expr(callee).0,
                Expr::Field { base, .. } if *base == *recv) =>
            {
                if !self.formal(*recv) {
                    return self.expr(*recv);
                }
                // A read-only concrete method on the whole formal contributes its own field mask.
                if self.capture.is_some()
                    || sig.recv != self.record.map(|(sid, _)| sid)
                    || (cs.mut_p | cs.scalar_mut | cs.close_p | cs.reset_p) != 0
                    || sig.params.iter().any(|p| !plain(c, self.facts, p.1))
                {
                    return false;
                }
                let Some(stmts) = body(c, self.facts, sig, args) else {
                    return false;
                };
                let formal = self.formal.take();
                let ok = self.block(stmts);
                self.formal = formal;
                ok
            }
            _ => false,
        }
    }
}

fn capture_sig(c: &Checked, op: ScfgOp) -> Option<&FnSig> {
    let ExprRes::Closure { thunk, captures } = c.expr_res.get(&ExprId(op.origin_expr))? else {
        return None;
    };
    let (_, None, false) = captures.get(op.aux as usize)? else { return None };
    let sig = c.fns.get(thunk.0 as usize)?;
    (sig.id == *thunk).then_some(sig)
}

// Another closure can retain the same binding or write through it later.
fn capture_reader(c: &Checked, sum: &Summary, op: ScfgOp) -> bool {
    let Some(sig) = capture_sig(c, op) else { return false };
    let Some(&cs) = sum.fns.get(sig.id.0 as usize) else { return false };
    if cs.ret_all || cs.glob_all || !sum.store_range(sig.id.0).is_empty() { return false; }
    let slot = sum.slot_facts(cs, sig.params.len() + 1 + op.aux as usize);
    !slot.ret_b && !slot.ret_a && !slot.glob_p && !slot.invoke_p && slot.write_flags() == 0
}

#[derive(Default)]
struct CaptureEffects {
    fields: u64,
    copied: bool,
    seen: bool,
    captured: bool,
}

type CaptureMap = crate::check::fx::FxMap<u64, CaptureEffects>;

fn capture_write(cfg: &Scfg, blocked: &mut CaptureMap, pid: u32, binding: bool) {
    let Some(p) = cfg.places.get(pid as usize) else { return };
    if !matches!(p.root_kind, SC_ROOT_LOCAL | SC_ROOT_PARAM) { return; }
    let Some(effects) = blocked.get_mut(&root_key(cfg, pid)) else { return };
    if effects.fields == u64::MAX { return; }
    let fresh = binding && !effects.seen && p.root_kind == SC_ROOT_LOCAL && p.projection_len == 0;
    effects.seen = true;
    if fresh { return; }
    let bit = first_field_bit(place_key(cfg, pid));
    effects.fields |= if bit == 0 { u64::MAX } else { bit };
}

// A borrowed closure reloads its binding on each invocation. Ordinary field loans
// follow a moved owner and expire on scalar writes, so rule those cases out.
pub(in super::super) fn capture_fields(
    c: &Checked, cfg: &mut Scfg, sum: &Summary, facts: &Facts, captures: &[(usize, u64)],
) {
    // Use one entry per captured binding and one effects pass for all literals.
    let mut blocked = CaptureMap::default();
    for &(_, root) in captures { blocked.entry(root).or_default(); }
    for (i, &op) in cfg.ops.iter().enumerate() {
        if matches!(op.kind, SC_ASSIGN | SC_MOVE | SC_COPY | SC_BORROW) {
            let binding = match op.kind {
                SC_ASSIGN => op.subkind == 0 || op.subkind == op_code(crate::ast::AssignOp::Set),
                SC_MOVE => op.target == 0,
                _ => true,
            };
            // A whole assignment still invalidates the selected field. Scalar siblings stay disjoint.
            if op.kind == SC_ASSIGN && op.subkind == op_code(crate::ast::AssignOp::Set)
                && op.flags == 0 && op.place == op.dst
                && cfg.places.get(op.dst as usize).is_some_and(|p| p.projection_len == 0)
                && blocked.get(&root_key(cfg, op.dst)).is_some_and(|b| b.captured)
                && let Some((sid, _)) = expr_ty(c, op.origin_expr).and_then(|ty| c.types.struct_id_of(ty))
                && let Some(record) = c.types.structs.get(sid.0 as usize)
                && !record.opaque && record.fields.iter().all(|f| is_scalar_ty(c, f.ty)) { continue; }
            // A direct field initializer before the first capture cannot change a live handle.
            let initial = op.kind == SC_ASSIGN && binding && op.block == cfg.entry
                && cfg.places.get(op.dst as usize).is_some_and(|p| p.projection_len == 1
                    && p.root_kind == SC_ROOT_LOCAL
                    && cfg.projections[p.projection_start as usize].kind == SC_PROJ_FIELD)
                && blocked.get(&root_key(cfg, op.dst)).is_some_and(|b| !b.captured);
            if !initial { capture_write(cfg, &mut blocked, op.dst, binding); }
        }
        match op.kind {
            SC_MOVE => capture_write(cfg, &mut blocked, op.src, false),
            SC_SWAP => {
                capture_write(cfg, &mut blocked, op.src, false);
                capture_write(cfg, &mut blocked, op.place, false);
            }
            SC_BORROW if op.subkind == 3 => {
                let Some(effects) = blocked.get_mut(&root_key(cfg, op.place)) else { continue };
                effects.seen = true;
                effects.captured = true;
                if effects.fields != u64::MAX && !capture_reader(c, sum, op) { effects.fields = u64::MAX; }
            }
            SC_CALL | SC_BORROW => capture_write(cfg, &mut blocked, op.place, false),
            SC_COPY if op.flags == SC_RETURN_FIELD => {
                if let Some(effects) = blocked.get_mut(&root_key(cfg, op.place)) { effects.fields = u64::MAX; }
            }
            SC_COPY => {
                let root = root_key(cfg, op.src);
                let Some(effects) = blocked.get_mut(&root) else { continue };
                effects.seen = true;
                if effects.fields == u64::MAX || place_key(cfg, op.src) != root { continue; }
                if !cfg.ops.get(i + 1).is_some_and(|next| {
                    // A direct field projection consumes its pointer temporary immediately.
                    next.kind == SC_COPY && next.src == op.dst && root_key(cfg, next.place) == root
                        && first_field_bit(place_key(cfg, next.place)) != 0
                }) {
                    effects.copied = true;
                }
            }
            _ => {}
        }
    }
    for &(i, root) in captures {
        let op = cfg.ops[i];
        let bits = capture_mask(c, sum, facts, op, &blocked[&root]);
        cfg.ops[i] = op.targets(bits as u32, (bits >> 32) as u32);
    }
}

// Zero retains the whole binding when the field walk or its context is incomplete.
fn capture_mask(c: &Checked, sum: &Summary, facts: &Facts, op: ScfgOp, effects: &CaptureEffects) -> u64 {
    if effects.fields == u64::MAX { return 0; }
    let Some((Expr::Lambda { move_captures: false, .. }, _)) =
        c.program.arena.exprs.get(op.origin_expr as usize) else { return 0 };
    let Some(sig) = capture_sig(c, op) else { return 0 };
    if sig.recv.is_some() { return 0; }
    let Some(stmts) = body(c, facts, sig, sig.params.len()) else { return 0 };
    let mut scan = Scan {
        c, facts, sum, formal: None, capture: Some(op.aux as usize),
        record: None, fields: 0, remaining: 128,
    };
    if !scan.block(stmts) || scan.fields == 0 || scan.fields & effects.fields != 0 { return 0; }
    let Some((sid, ty)) = scan.record else { return 0 };
    if effects.copied && matches!(c.types.get(ty), Ty::Ptr { .. }) { return 0; }
    let record = &c.types.structs[sid.0 as usize];
    if record.opaque { return 0; }
    // Inspect members directly even when the record itself is a container.
    let mut storage = write::StorageScan::new();
    let bits = record.fields.iter().fold(0, |bits, f| bits | storage.bits(c, f.ty));
    let shared = write::STRING | write::BYTE;
    let independent = bits & write::EXTERNAL == 0 && bits & shared != shared;
    if c.types.struct_id_of(ty).is_some() { return if independent { scan.fields } else { 0 }; }
    // Bit 63 requests a second load. Bit 62 also requires an exact address for the selected pointer.
    if scan.fields & (1 << 62) != 0 { return 0; }
    let mask = scan.fields | (1 << 63);
    if independent { return mask; }
    let field = &record.fields[scan.fields.trailing_zeros() as usize];
    if scan.fields.is_power_of_two() && matches!(c.types.get(field.ty), Ty::Ptr { .. }) {
        mask | (1 << 62)
    } else { 0 }
}
