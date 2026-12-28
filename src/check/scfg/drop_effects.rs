//! Find cleanup calls before resolving closure effect bounds.
//! At a join the owner may still be live even if another path transferred it.
use super::*;
use crate::check::{fx::FxMap, implicit::{Binding, LIVE, Owner}, safety_util::match_is_exhaustive};
use crate::span::FileId;
use crate::types::ErrSet;

fn local(cfg: &Scfg, id: u32, params: usize) -> Option<usize> {
    let p = cfg.places.get(id as usize)?;
    if p.projection_len != 0 { return None; }
    match p.root_kind {
        SC_ROOT_LOCAL => Some(p.root as usize),
        SC_ROOT_PARAM if p.root > 0 && p.root as usize <= params => Some(p.root as usize - 1),
        _ => None,
    }
}

fn site(o: ScfgOp) -> Span { Span { file: FileId(o.span.file), start: o.span.start, end: o.span.end } }

// Preserve the binding position or temporary producer across close resolution.
pub(in crate::check) struct Cleanup {
    pub owner: Owner,
    pub binding: Option<Binding>,
    pub producer: Option<ExprId>,
    pub disarm: Vec<ExprId>,
    pub writes: Vec<StmtId>,
}

pub(in crate::check) fn collect(c: &Checked, sm: &SourceMap, facts: &Facts, start: usize, fallible: &[bool], errors: &FxMap<ExprId, ErrSet>) -> Vec<Cleanup> {
    if !facts.flags.iter().any(|flags| flags & OWN != 0) { return Vec::new(); }
    let mut match_stmts = FxMap::default();
    let mut assignments = FxMap::default();
    for (i, (stmt, span)) in c.program.arena.stmts.iter().enumerate() {
        if let Stmt::Assign { value, .. } = stmt && facts.owns(c.ty_of(*value)) { assignments.insert(*value, StmtId(i as u32)); }
        if let Stmt::Match { scrut, arms } = stmt { match_stmts.insert(*scrut, (span.start, arms.as_slice())); }
    }
    let paths = Paths { c, sm, fallible, errors, match_stmts, assignments };
    let mut result = Vec::new();
    for (fid, _, _, _, body) in &c.fn_bodies[start..] {
        if body.is_empty() || c.erased_generated.contains(fid) || c.drops.helpers.contains_key(fid) { continue; }
        let f = &c.fns[fid.0 as usize];
        let cfg = lower_fn(c, sm, facts, f, body);
        if !cfg.failed { collect_fn(&paths, &cfg, facts, f, &mut result); }
    }
    result
}

struct Paths<'a> {
    c: &'a Checked,
    sm: &'a SourceMap,
    fallible: &'a [bool],
    errors: &'a FxMap<ExprId, ErrSet>,
    assignments: FxMap<ExprId, StmtId>,
    match_stmts: FxMap<ExprId, (u32, &'a [crate::ast::MatchArm])>,
}

impl Paths<'_> {
    // Lowering retains a failure edge for every try and a fallthrough edge
    // after the final match arm. Only count exits allowed by the typed source.
    fn impossible_exit(&self, cfg: &Scfg, op: ScfgOp, sources: &[u32]) -> bool {
        if matches!(op.flags, SC_GUARD | SC_RANGE_GUARD) || op.target == op.target2
            || op.src == SC_NO || op.origin_expr == SC_NO { return false; }
        let id = ExprId(op.origin_expr);
        let expr = self.c.program.arena.get_expr(id).0;
        if op.flags == SC_PROPAGATE {
            return matches!(*expr, Expr::Try(inner) if !self.fallible[inner.0 as usize])
                && !matches!(self.c.expr_res.get(&id), Some(ExprRes::OptTry));
        }
        let (scrut, arms) = if let Expr::MatchExpr { scrut, arms } = expr && sources[op.src as usize] == scrut.0 {
            (*scrut, arms.as_slice())
        } else if let Some(&(start, arms)) = self.match_stmts.get(&id) && op.span.start == start {
            (id, arms)
        } else { return false };
        let next = cfg.blocks[op.target2 as usize].terminator_op;
        if cfg.ops.get(next as usize).is_some_and(|n| n.subkind == SC_BRANCH && n.src == op.src && n.origin_expr == op.origin_expr) {
            return false;
        }
        match_is_exhaustive(&self.c.types, self.c.ty_of(scrut), arms)
    }
}

// A single direct parameter close establishes a definite transfer. A general
// may-close summary cannot disarm an owner on every returning path.
fn close_arg(paths: &Paths<'_>, cfg: &Scfg, facts: &Facts, op: ScfgOp, targets: &[Option<usize>]) -> Option<usize> {
    let c = paths.c;
    if op.target == 0 || op.origin_expr == SC_NO { return None; }
    let fid = summary::direct_call_id(c, op.origin_expr)? as usize;
    let body = &c.fn_bodies.get(fid)?.4;
    let sid = body.last()?;
    let arena = &c.program.arena;
    let Stmt::Expr(e) = *arena.get_stmt(*sid).0 else { return None };
    if !summary::closes_value(c, e.0) { return None; }
    let Expr::Call { callee, ref args, .. } = *arena.get_expr(e).0 else { return None };
    let base = match *arena.get_expr(callee).0 {
        Expr::Field { base, .. } => base,
        _ => args.first()?.value,
    };
    let ExprRes::Local(name) = c.expr_res.get(&base)? else { return None };
    let pi = c.fns[fid].params.iter().position(|p| p.0 == *name)?;
    let ai = args::actual_args(c, op.origin_expr).position(|a| a.param == Some(pi))?;
    let arg = *cfg.values.get(op.aux as usize + ai)?;
    let target = (*targets.get(arg as usize)?)?;
    if body.len() > 1 {
        // A straight-line prefix is harmless only if the original parameter
        // reaches the close unchanged, without an earlier exit.
        let inner = lower_fn(c, paths.sm, facts, &c.fns[fid], body);
        if inner.failed || inner.blocks.len() != 1 { return None; }
        let param = |p| local(&inner, p, c.fns[fid].params.len()) == Some(pi);
        for step in &inner.ops {
            if step.kind == SC_CLOSE && step.origin_expr == e.0 && param(step.place) { return Some(target); }
            if matches!(step.kind, SC_EXIT | SC_CALL | SC_CLOSE) || param(step.dst)
                || (step.kind == SC_BORROW && param(step.place)) { return None; }
        }
        return None;
    }
    Some(target)
}

#[derive(Clone, Copy)]
enum Event {
    Step(ScfgOp, Option<usize>),
    Cleanup(ExprId, Option<usize>),
    Propagate,
    Stranded(usize, ExprId),
}

// A pending operand only needs cleanup if a later operand can exit before dispatch.
// Keep the completion order of temporaries separately from their source expression.
struct Operands {
    completed: Vec<usize>,
    drops: Vec<Option<u32>>,
    fields: Vec<(u32, u32, usize)>,
    last_exit: usize,
}

impl Operands {
    fn new(cfg: &Scfg) -> Self {
        Self { completed: vec![0; cfg.places.len()], drops: vec![None; cfg.places.len()], fields: Vec::new(), last_exit: 0 }
    }

    fn discard(c: &Checked, cfg: &Scfg, o: ScfgOp) -> bool {
        o.kind == SC_MOVE && o.place == o.dst && cfg.places.get(o.dst as usize).is_some_and(|p|
            p.root_kind == SC_ROOT_TEMP && p.projection_len == 0
            && matches!(c.program.arena.exprs.get(p.root as usize), Some((Expr::Ident(name), _)) if name == "_"))
    }

    // Work backwards from cleanup to the producer so the expression's trust scope
    // is still active. An enum constructor consumes its payload without a signature.
    fn plan(&mut self, c: &Checked, cfg: &Scfg, o: ScfgOp) {
        if o.kind == SC_DROP && o.subkind == 2 {
            self.drops[o.place as usize] = Some(o.aux);
        } else if Self::discard(c, cfg, o) && cfg.places.get(o.src as usize).is_some_and(|p| p.root_kind == SC_ROOT_TEMP) {
            self.drops[o.src as usize] = Some(SC_NO);
        } else if o.kind == SC_CALL && o.target != 0
            && matches!(summary::resolved_call(c, o.origin_expr), Some(ExprRes::EnumVal(..) | ExprRes::EnumConstruct(..))) {
            for &p in &cfg.values[o.aux as usize..(o.aux + o.target) as usize] {
                if let Some(drop) = self.drops.get_mut(p as usize) { *drop = None; }
            }
        }
    }

    // A close followed by a store to the same field reinitializes it.
    fn closed(cfg: &Scfg, index: usize, p: ScfgPlace) -> bool {
        let path = |p: ScfgPlace| &cfg.projections[p.projection_start as usize..(p.projection_start + p.projection_len) as usize];
        for step in cfg.ops[..index].iter().rev() {
            if step.block != cfg.ops[index].block { break; }
            let pid = match step.kind { SC_MOVE => step.dst, SC_CLOSE => step.place, _ => continue };
            let Some(&q) = cfg.places.get(pid as usize) else { continue };
            if q.root != p.root || q.root_kind != p.root_kind || q.projection_len > p.projection_len { continue; }
            if path(p).iter().zip(path(q)).all(|(a, b)| a.kind == b.kind && a.value == b.value) {
                return step.kind == SC_CLOSE;
            }
        }
        false
    }

    #[allow(clippy::too_many_arguments)]
    fn events(&mut self, paths: &Paths<'_>, cfg: &Scfg, facts: &Facts, index: usize, o: ScfgOp,
              sources: &[u32], events: &mut Vec<Event>) {
        let c = paths.c;
        let arena = &c.program.arena;
        let mut cleanup = |id: u32, root: Option<usize>, source: Option<ScfgOp>| {
            let Some(&ty) = c.expr_ty.get(&ExprId(id)) else { return };
            if !facts.owns(ty) { return; }
            if let Some(step) = source && step.kind == SC_MOVE
                && let Some(slot) = local(cfg, step.src, c.fns[cfg.fn_id as usize].params.len()) {
                events.push(Event::Stranded(slot, ExprId(id)));
                return;
            }
            if root.is_none() && source.is_none() && !matches!(arena.get_expr(ExprId(id)).0,
                Expr::Call { .. } | Expr::ArrayLit(_) | Expr::StructLit { .. } | Expr::FStr(_) | Expr::Ident(_) | Expr::IfExpr { .. } | Expr::MatchExpr { .. })
                && !matches!(c.expr_res.get(&ExprId(id)), Some(ExprRes::EnumVal(..))) { return; }
            events.push(Event::Cleanup(ExprId(id), root));
        };
        if let Some(t) = self.completed.get_mut(o.dst as usize) { *t = index + 1; }
        if let Some(&Some(origin)) = self.drops.get(o.dst as usize) {
            // The selected value outlives the arm. Its consumer reads the joined slot.
            let joined = origin != SC_NO && origin == o.origin_expr && matches!(arena.get_expr(ExprId(origin)).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. });
            let id = if !joined && o.kind == SC_COPY && o.place == SC_NO && o.src != SC_NO { sources[o.src as usize] }
                else if origin != SC_NO { origin } else { o.origin_expr };
            cleanup(id, None, None);
        }
        match o.kind {
            SC_MOVE if o.dst != SC_NO => {
                let p = cfg.places[o.dst as usize];
                if p.projection_len == 0 {
                    if Self::discard(c, cfg, o) && cfg.places.get(o.src as usize).is_some_and(|p| p.root_kind != SC_ROOT_TEMP) {
                        cleanup(o.origin_expr, None, None);
                    }
                    return;
                }
                let start = p.projection_start as usize;
                let path = &cfg.projections[start..start + p.projection_len as usize];
                let target = path.last().unwrap().origin_expr;
                if p.root_kind == SC_ROOT_TEMP && o.place == SC_NO && path.len() == 1 {
                    self.fields.push((target, o.origin_expr, index + 1));
                } else if o.place == o.dst && path.iter().all(|s| s.kind == SC_PROJ_FIELD) {
                    let root = match p.root_kind {
                        SC_ROOT_LOCAL => p.root as usize,
                        SC_ROOT_PARAM if p.root > 0 => p.root as usize - 1,
                        _ => return,
                    };
                    // Replacing a live field does not consume the enclosing record.
                    if !Self::closed(cfg, index, p) { cleanup(target, Some(root), None); }
                }
            }
            SC_ASSIGN if o.origin_expr != SC_NO => {
                while let Some(&(parent, source, time)) = self.fields.last() {
                    if parent != o.origin_expr { break; }
                    self.fields.pop();
                    if time < self.last_exit { cleanup(source, None, Some(cfg.ops[time - 1])); }
                }
            }
            SC_CALL if o.target > 1 && self.last_exit != 0 => {
                for &pid in &cfg.values[o.aux as usize..(o.aux + o.target - 1) as usize] {
                    if let Some(&time) = self.completed.get(pid as usize)
                        && time != 0 && time < self.last_exit {
                        cleanup(sources[pid as usize], None, Some(cfg.ops[time - 1]));
                    }
                }
            }
            SC_EXIT if o.subkind == SC_BRANCH && o.flags == SC_PROPAGATE && o.target != o.target2 && o.origin_expr != SC_NO => {
                match arena.get_expr(ExprId(o.origin_expr)).0 {
                    Expr::Try(_) => self.last_exit = index + 1,
                    Expr::Catch { inner, arms, propagate: true, .. } => {
                        if let Some(tags) = paths.errors.get(inner)
                            && !arms.iter().any(|a| a.tags.is_empty())
                            && (tags.is_empty() || tags.iter().any(|tag| !arms.iter().any(|a| a.tags.contains(tag)))) {
                            self.last_exit = index + 1;
                            events.push(Event::Propagate);
                        }
                    }
                    _ => {}
                }
            }
            _ => {}
        }
    }
}

fn collect_fn(paths: &Paths<'_>, cfg: &Scfg, facts: &Facts, f: &FnSig, out: &mut Vec<Cleanup>) {
    let c = paths.c;
    let n = f.params.len();
    let slot = |id| local(cfg, id, n);
    let size = cfg.places.iter().filter(|p| p.root_kind == SC_ROOT_LOCAL).map(|p| p.root as usize + 1).max().unwrap_or(0).max(n);
    let mut owners = vec![None; size];
    for (i, &(_, ty, _)) in f.params.iter().enumerate() {
        if facts.owns(ty) { owners[i] = Some(Owner::new(f.id, f.span, ty)); }
    }
    // Keep the first store's declaration site, including for a later replacement.
    for &op in &cfg.ops {
        if op.kind != SC_MOVE || op.origin_expr == SC_NO { continue; }
        let Some(dst) = slot(op.dst) else { continue };
        if owners[dst].is_some() { continue; }
        let ty = c.ty_of(ExprId(op.origin_expr));
        if facts.owns(ty) { owners[dst] = Some(Owner::new(f.id, site(op), ty)); }
    }
    if owners.iter().all(Option::is_none) && !cfg.ops.iter().any(|o| o.kind == SC_DROP && o.subkind == 2
        || o.kind == SC_MOVE || o.kind == SC_EXIT && o.subkind == SC_BRANCH && o.flags == SC_PROPAGATE) { return; }
    let mut sites = vec![None; size];
    let mut writes = vec![0; size];
    writes[..n].fill(1);
    let mut operands = Operands::new(cfg);
    for &op in cfg.ops.iter().rev() {
        operands.plan(c, cfg, op);
        // Loop and pattern bindings can be borrowed payloads. Managed declarations
        // already recorded their explicit cleanup during type checking.
        if op.kind == SC_DROP && op.subkind == 0 && let Some(i) = slot(op.place) {
            match c.program.arena.stmts.get(op.aux as usize) {
                Some((Stmt::Assign { .. } | Stmt::DeclVar { value: Some(_), .. }, _)) => {
                    if op.flags == 0 && owners[i].is_some_and(|owner| owner.ty.0 == op.target) { sites[i] = Some(StmtId(op.aux)); }
                }
                Some((Stmt::DeclVar { .. }, _)) => {}
                _ => owners[i] = None,
            }
        }
        // An owned optional payload has its own type and cleanup site, even without a declaration.
        if op.kind == SC_MOVE && op.flags == SC_BIND_PAYLOAD && let Some(i) = slot(op.dst) {
            owners[i] = Some(Owner::new(f.id, site(op), TyId(op.aux)));
        }
        if matches!(op.kind, SC_ASSIGN | SC_COPY) && let Some(i) = slot(op.dst) { writes[i] += 1; }
    }
    let mut by_block = vec![Vec::new(); cfg.blocks.len()];
    let mut copied = vec![None; cfg.places.len()];
    let mut sources = vec![SC_NO; cfg.places.len()];
    let mut targets = vec![None; cfg.places.len()];
    let mut alias = vec![(SC_NO, None); size];
    let mut stores = FxMap::<usize, Vec<StmtId>>::default();
    let mut disarms = FxMap::<usize, Vec<ExprId>>::default();
    let mut extra = false;
    for (index, mut op) in cfg.ops.iter().copied().enumerate() {
        // Only carry an address across blocks if its binding has a unique write.
        let target = |i: usize| if writes[i] == 1 || alias[i].0 == op.block { alias[i].1 } else { None };
        if op.dst != SC_NO { sources[op.dst as usize] = op.origin_expr; }
        if op.kind == SC_BORROW && op.dst != SC_NO && op.origin_expr != SC_NO
            && matches!(c.program.arena.get_expr(ExprId(op.origin_expr)).0, Expr::AddrOf(_)) {
            targets[op.dst as usize] = slot(op.place);
        }
        if op.kind == SC_COPY && op.src == op.place && op.dst != SC_NO {
            let source = slot(op.src);
            copied[op.dst as usize] = source;
            targets[op.dst as usize] = source.and_then(target);
        }
        // Keep normal receiver reads and borrows live. Only whole-value transfers
        // disarm a binding. Partial moves and replacement need separate field plans.
        let mut invalidate = |pid: u32| {
            if let Some(p) = cfg.places.get(pid as usize) && p.root_kind == SC_ROOT_LOCAL { sites[p.root as usize] = None; }
        };
        let mut id = op.origin_expr;
        let transfer = match op.kind {
            SC_CLOSE => {
                if slot(op.place).is_none() { invalidate(op.place); }
                slot(op.place).map(|i| target(i).unwrap_or(i))
            }
            SC_CALL => close_arg(paths, cfg, facts, op, &targets),
            SC_MOVE => {
                if slot(op.src).is_none() { invalidate(op.src); }
                if let Some(i) = slot(op.dst) && op.subkind == 0 && op.target != 0 && op.target != SC_NO
                    && let Some(&sid) = paths.assignments.get(&ExprId(id)) {
                    stores.entry(i).or_default().push(sid);
                } else if slot(op.dst).and_then(|i| owners[i]).is_none_or(|owner| owner.span != site(op)) { invalidate(op.dst); }
                slot(op.src)
            }
            SC_COPY | SC_EXIT if op.src != SC_NO && op.place == SC_NO
                // A named arm taken by value already used SC_MOVE. A projected branch only reads it.
                && (op.kind == SC_EXIT && op.subkind == SC_RETURN || op.kind == SC_COPY
                    && (id == SC_NO || !matches!(c.program.arena.get_expr(ExprId(id)).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. })))
                && facts.owns(if op.kind == SC_EXIT || id == SC_NO { f.ret } else { c.ty_of(ExprId(id)) }) => {
                // Use the selected arm's expression, before control rejoins.
                id = sources[op.src as usize];
                copied[op.src as usize]
            }
            SC_UNINIT | SC_SWAP => { invalidate(op.place); None }
            SC_COPY if op.flags != 0 => { invalidate(op.place); None }
            _ => None,
        };
        if let Some(i) = transfer && owners[i].is_some() {
            if id == SC_NO { sites[i] = None; }
            else { disarms.entry(i).or_default().push(ExprId(id)); }
        }
        if matches!(op.kind, SC_ASSIGN | SC_COPY) && let Some(i) = slot(op.dst) {
            alias[i] = (op.block, targets.get(op.src as usize).copied().flatten());
        }
        if op.kind == SC_EXIT && op.subkind == SC_BRANCH && paths.impossible_exit(cfg, op, &sources) { op.target2 = op.target; }
        let events = &mut by_block[op.block as usize];
        let before = events.len();
        operands.events(paths, cfg, facts, index, op, &sources, events);
        // A later operand can still exit. Keep ownership until dispatch or
        // construction completes so the early exit closes the pending value.
        for &event in &events[before..] {
            if let Event::Stranded(i, source) = event && let Some(ids) = disarms.get_mut(&i)
                && let Some(id) = ids.iter_mut().rev().find(|e| **e == source) { *id = ExprId(op.origin_expr); }
        }
        extra |= events.len() != before;
        if transfer.is_some() || matches!(op.kind, SC_MOVE | SC_DROP | SC_TRUST | SC_EXIT) {
            events.push(Event::Step(op, transfer));
        }
    }
    let mut scope = vec![false; size];
    // Independent 64-bit groups keep the worklist linear in the number of blocks.
    let mut seen = FxMap::<ExprId, usize>::default();
    for base in (0..size.max(1)).step_by(64) {
        let end = size.min(base + 64);
        let mut tracked = 0;
        let mut params = 0;
        for (bit, o) in owners[base..end].iter().enumerate() {
            if o.is_some() { tracked |= 1u64 << bit; }
            if base + bit < n { params = tracked; }
        }
        if tracked == 0 && !(extra && base == 0) { continue; }
        let mask = |v: Option<usize>| v.filter(|i| (base..end).contains(i)).map_or(0, |i| tracked & (1 << (i - base)));
        let mut inputs = vec![None; cfg.blocks.len()];
        let mut queue = vec![cfg.entry as usize];
        inputs[cfg.entry as usize] = Some((params, 0u32));
        let mut exits = 0u64;
        let mut replaced = 0u64;
        while let Some(block) = queue.pop() {
            let (mut live, mut trust) = inputs[block].unwrap();
            for &event in &by_block[block] {
                let (op, transfer) = match event {
                    Event::Step(op, transfer) => (op, transfer),
                    Event::Propagate => { exits |= live; continue; }
                    Event::Stranded(slot, _) => { exits |= mask(Some(slot)); continue; }
                    Event::Cleanup(id, root) => {
                        if root.map_or(base != 0, |_| live & mask(root) == 0) { continue; }
                        let index = seen.entry(id).or_insert_with(|| {
                            out.push(Cleanup {
                                owner: Owner::new(f.id, c.program.arena.get_expr(id).1, c.ty_of(id)),
                                binding: None, producer: root.is_none().then_some(id), disarm: Vec::new(), writes: Vec::new(),
                            });
                            out.len() - 1
                        });
                        out[*index].owner.trusted &= trust != 0;
                        continue;
                    }
                };
                live &= !mask(transfer);
                match op.kind {
                    SC_TRUST if op.subkind == SC_TRUST_ENTER => trust += 1,
                    SC_TRUST => trust = trust.saturating_sub(1),
                    SC_MOVE => {
                        let bit = mask(slot(op.dst));
                        if bit == 0 { continue; }
                        let i = base + bit.trailing_zeros() as usize;
                        let owner = owners[i].as_mut().unwrap();
                        if owner.span == site(op) { scope[i] = trust != 0; }
                        if live & bit != 0 { replaced |= bit; owner.trusted &= trust != 0; }
                        live |= bit;
                    }
                    SC_DROP if op.subkind == 0 && op.flags == 0 => {
                        let bit = mask(slot(op.place));
                        exits |= live & bit;
                        live &= !bit;
                    }
                    SC_EXIT if op.subkind == SC_RETURN => {
                        exits |= live & params;
                    }
                    SC_EXIT if op.subkind == SC_BRANCH => for target in [op.target2, op.target] {
                        let Some(input) = inputs.get_mut(target as usize) else { continue };
                        if input.is_some_and(|(old, _)| live & !old == 0) { continue; }
                        let (bits, _) = input.get_or_insert((0, trust));
                        *bits |= live;
                        queue.push(target as usize);
                    },
                    _ => {}
                }
            }
        }
        let mut pending = exits | replaced;
        while pending != 0 {
            let i = base + pending.trailing_zeros() as usize;
            let mut owner = owners[i].unwrap();
            if exits & (1 << (i - base)) != 0 { owner.trusted &= scope[i]; }
            let binding = if i < n { Some(Binding::Param(f.id, i)) }
                else { sites[i].map(|sid| Binding::Local(sid, 0)) };
            let mut disarm = Vec::new();
            let mut writes = Vec::new();
            if binding.is_some() {
                if exits & (1 << (i - base)) != 0 { owner.exits = LIVE; }
                writes = stores.remove(&i).unwrap_or_default();
                disarm = disarms.remove(&i).unwrap_or_default();
                owner.flag = !disarm.is_empty();
            }
            out.push(Cleanup { owner, binding, producer: None, disarm, writes });
            pending &= pending - 1;
        }
    }
}
