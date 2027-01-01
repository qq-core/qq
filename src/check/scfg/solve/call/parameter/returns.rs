//! Track the formal inputs of fields in a returned record or tuple.
use super::*;
use crate::ast::{AssignOp, Stmt};
use crate::check::fx::FxMap;
use crate::check::scfg::summary::{FnSummary, field_writes::project_write, resolved_call};
use crate::types::{FnId, TyId};

#[derive(Clone, Copy)]
struct Origin { slot: u32, ty: TyId, path: u64 }

struct Origins<'a> {
    c: &'a Checked,
    facts: &'a Facts,
    fid: FnId,
    locals: FxMap<&'a str, (std::ops::Range<usize>, u64)>,
    siblings: u64,
    rows: Vec<Origin>,
    calls: usize,
    cutover: bool,
}

fn direct(c: &Checked, id: ExprId) -> Option<FnId> {
    let ExprRes::Fn(fid) = resolved_call(c, id.0)? else { return None };
    let sig = &c.fns[fid.0 as usize];
    let (body_id, _, reqs, ensures, body) = c.fn_bodies.get(fid.0 as usize)?;
    if body_id != fid || body.is_empty() || sig.recv.is_some() || sig.recv_enum.is_some()
        || !reqs.is_empty() || !ensures.is_empty() || sig.fallible || !sig.errs.is_empty()
        || sig.has_trust || sig.has_arena_trust { return None; }
    Some(*fid)
}

pub(in crate::check::scfg::solve::call) fn inert(c: &Checked, mut id: ExprId) -> bool {
    loop {
        match *c.program.arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) => return true,
            Expr::Ident(_) => return matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))),
            Expr::Field { base, .. } => id = base,
            _ => return false,
        }
    }
}

// A field path is precise only when every pointer load cancels an address.
// Keep the pending load count separate from the field key until then.
fn place(c: &Checked, id: ExprId, depth: u8, initial: i8) -> Option<(&str, u64, i8)> {
    if depth > 16 { return None; }
    let base = |e| place(c, e, depth + 1, initial);
    match *c.program.arena.get_expr(id).0 {
        Expr::Ident(_) => match c.expr_res.get(&id)? {
            ExprRes::Local(name) => Some((name, 0, initial)),
            ExprRes::SelfField(_, i) if initial == -1 => Some(("self", compose_field(0, *i as u64), 0)),
            _ => None,
        },
        Expr::Cast { inner, .. } if c.ty_of(inner) == c.ty_of(id) => base(inner),
        Expr::AddrOf(e) => {
            let (name, key, loads) = base(e)?;
            (loads >= 0).then_some((name, key, loads - 1))
        }
        Expr::Deref(e) => {
            let (name, key, loads) = base(e)?;
            Some((name, key, loads + 1))
        }
        Expr::Field { base: e, .. } => {
            let ExprRes::FieldAccess(owner, i) = c.expr_res.get(&id)? else { return None };
            let (sid, ptr) = c.types.struct_id_of(c.ty_of(e))?;
            let (name, key, loads) = base(e)?;
            let key = compose_field(key, *i as u64);
            (sid == *owner && loads + i8::from(ptr) == 0 && !saturated_path(key)).then_some((name, key, 0))
        }
        _ => None,
    }
}

// The caller supplies the pointee. Cancel just its leading load, so a
// pointer field inside the record cannot be mistaken for inline storage.
pub(in crate::check::scfg::solve::call) fn returned_field_path(c: &Checked, field: ExprId) -> Option<(&str, u64)> {
    let (name, key, 0) = place(c, field, 0, -1)? else { return None };
    (key != 0).then_some((name, key))
}

impl<'a> Origins<'a> {
    fn collect(&mut self, ty: TyId) -> Option<usize> {
        let c = self.c;
        let sig = &c.fns[self.fid.0 as usize];
        if sig.ret != ty || sig.params.len() > 62 { return None; }
        let (last, before) = c.fn_bodies[self.fid.0 as usize].4.split_last()?;
        for &sid in before {
            // Only declarations and first assignments have a recorded binding type.
            let &local_ty = c.stmt_var_ty.get(&sid)?;
            let (name, value) = match c.program.arena.get_stmt(sid).0 {
                Stmt::DeclVar { name, value: Some(e), .. } => (name, *e),
                Stmt::Assign { target, op: AssignOp::Set, value } => {
                    let ExprRes::Local(name) = c.expr_res.get(target)? else { return None };
                    (name, *value)
                }
                _ => return None,
            };
            if sig.param_index(name).is_some() { return None; }
            let start = self.rows.len();
            self.value(value, local_ty, 0)?;
            let binding = (start..self.rows.len(), std::mem::take(&mut self.siblings));
            if self.locals.insert(name, binding).is_some() { return None; }
        }
        let (Stmt::Expr(e) | Stmt::Return(Some(e))) = *c.program.arena.get_stmt(*last).0 else { return None };
        let start = self.rows.len();
        self.value(e, ty, 0)?;
        Some(start)
    }

    fn push(&mut self, row: Origin) -> Option<()> {
        if self.rows.len() >= 64 || row.path & (1 << 52) != 0 { return None; }
        self.rows.push(row);
        Some(())
    }

    fn value(&mut self, id: ExprId, ty: TyId, path: u64) -> Option<()> {
        let c = self.c;
        if saturated_path(path) { return None; }
        if !self.facts.escape(ty) && !self.facts.owns(ty) && inert(c, id) { return Some(()); }
        if c.ty_of(id) != ty { return None; }
        match c.program.arena.get_expr(id).0 {
            Expr::StructLit { fields, .. } => {
                let Ty::Struct(sid) = *c.types.get(ty) else { return None };
                let info = &c.types.structs[sid.0 as usize];
                for (i, f) in fields.iter().enumerate() {
                    let k = f.name.as_ref().map_or(Some(i), |name| info.field_index(name))?;
                    self.value(f.value, info.fields.get(k)?.ty, compose_field(path, k as u64))?;
                }
                return Some(());
            }
            Expr::Str(_) if ty == c.types.str_ => return Some(()),
            Expr::Call { args, .. } => return self.forward(id, ty, path, args.len()),
            _ => {}
        }
        let (name, prefix, 0) = place(c, id, 0, 0)? else { return None };
        if prefix != 0 && !self.cutover { return None; }
        let sig = &c.fns[self.fid.0 as usize];
        if let Some(pi) = sig.param_index(name) {
            if prefix != 0 || sig.params[pi].1 != ty || sig.default_of(pi).is_some()
                || !(matches!(c.types.get(ty), Ty::Ptr { .. }) || c.types.is_slice_like(ty)) { return None; }
            return self.push(Origin { slot: pi as u32 + 1, ty, path });
        }
        // Rebase only the selected local's descendants onto the destination field.
        let (range, siblings) = self.locals.get(name)?.clone();
        self.siblings |= siblings;
        for i in range {
            let row = self.rows[i];
            if prefix == 0 {
                self.push(Origin { path: project_write(path, row.path), ..row })?;
            } else if let Some(key) = copy_dep_place(row.path, path, prefix) {
                self.push(Origin { path: key, ..row })?;
            } else {
                self.siblings |= 1 << row.slot;
            }
        }
        Some(())
    }

    fn forward(&mut self, id: ExprId, ty: TyId, path: u64, count: usize) -> Option<()> {
        let c = self.c;
        let fid = direct(c, id)?;
        let sig = &c.fns[fid.0 as usize];
        if sig.params.len() != count || sig.ret != ty { return None; }
        if count == 0 {
            let [stmt] = c.fn_bodies[fid.0 as usize].4.as_slice() else { return None };
            let (Stmt::Expr(e) | Stmt::Return(Some(e))) = *c.program.arena.get_stmt(*stmt).0 else { return None };
            return (c.ty_of(e) == ty && matches!(c.program.arena.get_expr(e).0, Expr::StructLit { fields, .. } if fields.is_empty()))
                .then_some(());
        }
        if !self.cutover || self.calls >= 8 || count > 62 || !matches!(c.types.get(ty), Ty::Struct(_))
            || c.erased_generated.contains(&fid) || self.facts.cleanup.has_drops(fid) { return None; }
        let mut args = vec![None; count];
        for a in actual_args(c, id.0) {
            let pi = a.param?;
            let t = sig.params.get(pi)?.1;
            if sig.default_of(pi).is_some() || c.ty_of(a.expr) != t || !inert(c, a.expr)
                || !(matches!(c.types.get(t), Ty::Ptr { .. }) || c.types.is_slice_like(t) || is_scalar_ty(c, t))
                || args[pi].replace(a.expr).is_some() { return None; }
        }
        let mut nested = Self { fid, calls: self.calls + 1, siblings: 0, locals: FxMap::default(), rows: Vec::new(), ..*self };
        let start = nested.collect(ty)?;
        self.calls = nested.calls;
        for row in &nested.rows[start..] {
            nested.siblings &= !(1 << row.slot);
            self.value(args[row.slot as usize - 1]?, row.ty, project_write(path, row.path))?;
        }
        // Translate unselected formal slots using the same named arguments as field paths.
        while nested.siblings != 0 {
            let i = nested.siblings.trailing_zeros() as usize - 1;
            nested.siblings &= nested.siblings - 1;
            let mark = self.rows.len();
            self.value(args[i]?, sig.params[i].1, 0)?;
            for row in &self.rows[mark..] { self.siblings |= 1 << row.slot; }
            self.rows.truncate(mark);
        }
        Some(())
    }
}

// Install the field map atomically. A partial map would hide the aggregate fallback.
pub(in crate::check::scfg::solve::call) fn returned_record(
    c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, op: ScfgOp, cs: &FnSummary, dst: u64,
) -> bool {
    if cs.ret_b == 0 || cs.ret_all || cs.wide != 0 || cs.glob_all || st.saturated || st.trust != 0
        || cs.ret_a | cs.mut_p | cs.scalar_mut | cs.close_p | cs.close_borrow | cs.reset_p | cs.invoke_p
            | cs.glob_p | cs.glob_mut != 0 { return false; }
    let Some(ty) = expr_ty(c, op.origin_expr) else { return false };
    let Ty::Struct(sid) = *c.types.get(ty) else { return false };
    let Some(fid) = direct(c, ExprId(op.origin_expr)) else { return false };
    let mut map = Origins { c, facts, fid, siblings: 0, locals: FxMap::default(), rows: Vec::new(), calls: 0, cutover: cfg.cutover };
    let Some(start) = map.collect(ty) else { return false };
    let tuple = c.types.structs[sid.0 as usize].name.starts_with("__tup$");
    // Unselected fields may explain extra bits in the aggregate summary.
    // Keep those dependencies on the whole value only.
    let fields = map.rows[start..].iter().fold(0u64, |bits, row| bits | 1 << row.slot);
    let mut missing = cs.ret_b & !fields;
    if fields == 0 || fields & !cs.ret_b != 0 || missing & !map.siblings != 0 { return false; }
    while missing != 0 {
        let slot = missing.trailing_zeros();
        missing &= missing - 1;
        let ty = c.fns[fid.0 as usize].params[slot as usize - 1].1;
        if map.push(Origin { slot, ty, path: 0 }).is_none() { return false; }
    }
    let mut inputs = Vec::new();
    for row in &map.rows[start..] {
        let view = c.types.is_slice_like(row.ty);
        if view && !cfg.cutover && !tuple { return false; }
        let (src, Some(arg)) = slot(c, cfg, op, row.slot) else { return false };
        if src as usize >= cfg.places.len() || c.ty_of(arg) != row.ty { return false; }
        let key = place_key(cfg, src);
        let place = project_write(dst, row.path);
        if key == u64::MAX || saturated_path(place) { return false; }
        if !view && (!matches!(c.program.arena.get_expr(arg).0, Expr::Ident(_) | Expr::AddrOf(_))
            || assign::view_slot(c, st, key, arg).is_some() || reach::vector_payload(c, row.ty, ty, true)) { return false; }
        let before = inputs.len();
        for &d in st.source_deps(key) {
            if st.deps.len() + (inputs.len() + 1) * 2 > MAX_DEPENDENCIES || d.generation != 0 || !d.physical()
                || saturated_path(d.target) || d.target == dst || d.target == place { return false; }
            if view {
                if d.kind > 1 || root_kind(d.target) == SC_ROOT_TEMP
                    || !tuple && (root_kind(d.target) != SC_ROOT_LOCAL || d.target != root_only(d.target)) { return false; }
            } else if !d.address || d.conditional || d.storage.is_some() || inputs.len() != before { return false; }
            inputs.push(Dep { place, address: !view && d.address, ..d });
        }
        if inputs.len() == before { return false; }
    }
    for d in inputs {
        let _ = add_dep(st, Dep { place: dst, ..d });
        if d.place != dst { let _ = add_dep(st, d); }
    }
    true
}
