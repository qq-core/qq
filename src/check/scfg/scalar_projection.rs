//! Positive facts for by-value formals used only through scalar reads.
use super::super::Facts;
use crate::ast::{AssignOp, Decl, Expr, ExprId, FPart, GuardAction, Stmt, StmtId};
use crate::check::{Checked, ExprRes, FnSig, fx::FxSet};
use crate::types::{FnId, Ty, TyId};

const BLOCKED: u8 = 0;
const UNREAD: u8 = 1;
const READ: u8 = 2;

type Slot = (u32, usize);
type Forward = (usize, Slot);

struct Candidate {
    slot: Slot,
    head: usize,
}

// Forwarding copies the value only if every destination formal also qualifies.
// The shared budget rejects cycles and bounds the work for branching chains.
fn proven(all: &[Candidate], calls: &[Forward], c: &Candidate, budget: &mut usize) -> bool {
    let mut head = c.head;
    while head != 0 {
        let (previous, target) = calls[head - 1];
        head = previous;
        if *budget == 0 {
            return false;
        }
        *budget -= 1;
        let Ok(i) = all.binary_search_by_key(&target, |x| x.slot) else {
            return false;
        };
        if !proven(all, calls, &all[i], budget) {
            return false;
        }
    }
    true
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(in crate::check::scfg) struct ScalarProjections(Vec<Slot>);

impl ScalarProjections {
    pub(super) fn collect(c: &Checked, facts: &Facts) -> Self {
        let declared: FxSet<_> = c
            .program
            .modules
            .iter()
            .enumerate()
            .flat_map(|(mi, module)| {
                module.decls.iter().filter_map(move |d| match d {
                    Decl::Fn(f) => Some((mi, f.span.file, f.span.start)),
                    _ => None,
                })
            })
            .collect();
        let mut candidates = Vec::new();
        let mut calls = Vec::new();
        let mut states = Vec::new();
        let mut heads = Vec::new();
        for (fid, _, req, ens, body) in &c.fn_bodies {
            if body.is_empty() || !req.is_empty() || !ens.is_empty() {
                continue;
            }
            let Some(sig) = c.fns.get(fid.0 as usize) else { continue };
            if sig.id != *fid || sig.has_trust || !declared.contains(&(sig.module, sig.span.file, sig.span.start)) {
                continue;
            }
            states.clear();
            states.extend(sig.params.iter().enumerate().map(|(i, (name, ty, implicit))| {
                let record = matches!(c.types.get(*ty), Ty::Struct(sid) if !c.types.structs[sid.0 as usize].opaque);
                if (record || *ty == c.types.str_)
                    && !facts.moves(*ty)
                    && !implicit
                    && name != "_"
                    && sig.default_of(i).is_none()
                    && sig.params.iter().filter(|p| p.0 == *name).count() == 1
                {
                    UNREAD
                } else {
                    BLOCKED
                }
            }));
            if !states.contains(&UNREAD) {
                continue;
            }
            heads.clear();
            heads.resize(states.len(), 0);
            let first = calls.len();
            let mut scan = Scan {
                heads: &mut heads,
                calls: &mut calls,
                c,
                sig,
                states: &mut states,
                unsupported: false,
            };
            scan.block(body, scalar(c, sig.ret) || sig.ret == c.types.void, 0);
            if scan.unsupported {
                calls.truncate(first);
                continue;
            }
            for (i, &state) in states.iter().enumerate() {
                if state == READ {
                    candidates.push(Candidate {
                        slot: (fid.0, i),
                        head: heads[i],
                    });
                }
            }
        }
        candidates.sort_unstable_by_key(|p| p.slot);
        Self(
            candidates
                .iter()
                .filter(|p| proven(&candidates, &calls, p, &mut 32))
                .map(|p| p.slot)
                .collect(),
        )
    }
}

fn scalar(c: &Checked, ty: TyId) -> bool {
    matches!(c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
}

struct Scan<'a> {
    c: &'a Checked,
    sig: &'a FnSig,
    states: &'a mut [u8],
    heads: &'a mut [usize],
    calls: &'a mut Vec<Forward>,
    unsupported: bool,
}

impl Scan<'_> {
    fn formal(&self, name: &str) -> Option<usize> {
        self.sig.params.iter().position(|p| p.0 == name)
    }

    // Rust's checked local resolution carries the name. Veto any explicit shadow
    // or redefinition with that name before relying on it as a formal identity.
    fn block_name(&mut self, name: &str) {
        if let Some(i) = self.formal(name) {
            self.states[i] = BLOCKED;
        }
    }

    fn projection(&self, mut id: ExprId) -> Option<usize> {
        let mut projected = false;
        while let Expr::Field { base, .. } = self.c.program.arena.get_expr(id).0 {
            projected = true;
            let (sid, field) = match self.c.expr_res.get(&id)? {
                ExprRes::FieldAccess(sid, field) => (sid, field),
                ExprRes::SliceLen if self.c.ty_of(*base) == self.c.types.str_ => { id = *base; break; }
                _ => return None,
            };
            if self.c.types.get(self.c.ty_of(*base)) != &Ty::Struct(*sid) {
                return None;
            }
            let record = &self.c.types.structs[sid.0 as usize];
            if record.opaque || record.fields.get(*field)?.ty != self.c.ty_of(id) {
                return None;
            }
            id = *base;
        }
        if !projected {
            return None;
        }
        let ExprRes::Local(name) = self.c.expr_res.get(&id)? else {
            return None;
        };
        let i = self.formal(name)?;
        (self.sig.params[i].1 == self.c.ty_of(id)).then_some(i)
    }

    fn forward(&mut self, id: ExprId, f: &FnSig, pi: usize) -> bool {
        let Some(ExprRes::Local(name)) = self.c.expr_res.get(&id) else {
            return false;
        };
        let Some(i) = self.formal(name) else { return false };
        let Some((_, ty, false)) = f.params.get(pi) else {
            return false;
        };
        if self.states[i] == BLOCKED
            || self.sig.params[i].1 != *ty
            || self.c.ty_of(id) != *ty
            || !matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
        {
            return false;
        }
        self.calls.push((self.heads[i], (f.id.0, pi)));
        self.heads[i] = self.calls.len();
        self.states[i] = READ;
        true
    }

    fn expr(&mut self, id: ExprId, observe: bool, depth: usize) {
        if self.unsupported {
            return;
        }
        if depth == 128 {
            self.unsupported = true;
            return;
        }
        let observe = observe && scalar(self.c, self.c.ty_of(id));
        if observe && let Some(i) = self.projection(id) {
            if self.states[i] == UNREAD {
                self.states[i] = READ;
            }
            return;
        }
        let depth = depth + 1;
        match self.c.program.arena.get_expr(id).0 {
            Expr::Int(_)
            | Expr::Float(_)
            | Expr::Char(_)
            | Expr::Bool(_)
            | Expr::Str(_)
            | Expr::None
            | Expr::DotIdent(_) => {}
            Expr::Ident(name) => match self.c.expr_res.get(&id) {
                Some(ExprRes::Local(name)) => self.block_name(name),
                Some(ExprRes::WithField(..)) | None => self.block_name(name),
                _ => {}
            },
            Expr::Unary { inner, .. } | Expr::Cast { inner, .. } => self.expr(*inner, observe, depth),
            Expr::Binary { lhs, rhs, .. } => {
                let observed = observe && scalar(self.c, self.c.ty_of(*lhs)) && scalar(self.c, self.c.ty_of(*rhs));
                self.expr(*lhs, observed, depth);
                self.expr(*rhs, observed, depth);
            }
            Expr::ChainedCmp { vals, .. } => {
                let observed = observe && vals.iter().all(|&value| scalar(self.c, self.c.ty_of(value)));
                for &value in vals {
                    self.expr(value, observed, depth);
                }
            }
            Expr::InList { val, items } => {
                let observed = observe
                    && scalar(self.c, self.c.ty_of(*val))
                    && items.iter().all(|&value| scalar(self.c, self.c.ty_of(value)));
                self.expr(*val, observed, depth);
                for &value in items {
                    self.expr(value, observed, depth);
                }
            }
            Expr::Field { base, .. }
            | Expr::GenericRef { base, .. }
            | Expr::AddrOf(base)
            | Expr::Deref(base)
            | Expr::Try(base) => self.expr(*base, false, depth),
            // Bounds are evaluated by value even when the indexed place is borrowed or written.
            Expr::Index { base, idx, .. } => {
                self.expr(*base, false, depth);
                self.expr(*idx, true, depth);
            }
            Expr::Coalesce { lhs, rhs } => {
                self.expr(*lhs, false, depth);
                self.expr(*rhs, observe, depth);
            }
            Expr::Slice { base, start, end } => {
                self.expr(*base, false, depth);
                for value in [*start, *end].into_iter().flatten() {
                    self.expr(value, true, depth);
                }
            }
            Expr::Call { callee, args, .. } => {
                self.expr(*callee, false, depth);
                let sig = match self.c.expr_res.get(callee) {
                    Some(ExprRes::Fn(f) | ExprRes::MethodCall { func: f, .. }) => self.c.fns.get(f.0 as usize),
                    _ => None,
                };
                let forward = sig.filter(|f| {
                    matches!(self.c.expr_res.get(callee), Some(ExprRes::Fn(_)))
                        && f.recv.is_none()
                        && f.recv_enum.is_none()
                        && !f.has_arena_trust
                        && args.len() == f.params.len()
                        && !f.defaults.iter().any(Option::is_some)
                });
                let order = self.c.call_arg_order.get(&id);
                for (i, a) in args.iter().enumerate() {
                    let pi = order.and_then(|o| o.get(i)).copied().unwrap_or(i);
                    let copied = sig.and_then(|f| f.params.get(pi)).is_some_and(|p| scalar(self.c, p.1));
                    if !copied && forward.is_some_and(|f| self.forward(a.value, f, pi)) {
                        continue;
                    }
                    self.expr(a.value, copied, depth);
                }
            }
            Expr::StructLit { fields, .. } => {
                let record = match *self.c.types.get(self.c.ty_of(id)) {
                    Ty::Struct(sid) => Some(&self.c.types.structs[sid.0 as usize]),
                    _ => None,
                };
                for (i, f) in fields.iter().enumerate() {
                    let field = record.and_then(|r| {
                        let index = f.name.as_ref().map_or(Some(i), |name| r.field_index(name))?;
                        r.fields.get(index)
                    });
                    self.expr(f.value, field.is_some_and(|v| scalar(self.c, v.ty)), depth);
                }
            }
            Expr::ArrayLit(items) => {
                let copied = matches!(*self.c.types.get(self.c.ty_of(id)),
                    Ty::Array { inner, .. } | Ty::Slice { inner, .. } if scalar(self.c, inner));
                for &value in items {
                    self.expr(value, copied, depth);
                }
            }
            Expr::FStr(parts) => {
                for p in parts {
                    if let FPart::Expr(value, _) = p {
                        self.expr(*value, false, depth);
                    }
                }
            }
            Expr::IfExpr {
                cond_bind,
                cond,
                then_body,
                elifs,
                else_body,
            } => {
                if cond_bind.is_some() || elifs.iter().any(|(bind, _, _)| bind.is_some()) {
                    self.unsupported = true;
                    return;
                }
                self.expr(*cond, true, depth);
                self.block(then_body, observe, depth);
                for (_, c, b) in elifs {
                    self.expr(*c, true, depth);
                    self.block(b, observe, depth);
                }
                self.block(else_body, observe, depth);
            }
            Expr::MatchExpr { scrut, arms } => self.match_arms(*scrut, arms, observe, depth),
            Expr::Lambda { .. } | Expr::Trust { .. } | Expr::Catch { .. } => self.unsupported = true,
        }
    }

    fn match_arms(&mut self, scrut: ExprId, arms: &[crate::ast::MatchArm], observe: bool, depth: usize) {
        // Scalar patterns cannot bind a borrowed payload. Every arm still contributes uses.
        if !scalar(self.c, self.c.ty_of(scrut)) {
            self.unsupported = true;
            return;
        }
        self.expr(scrut, true, depth);
        for arm in arms {
            self.block(&arm.body, observe, depth);
        }
    }

    fn block(&mut self, body: &[StmtId], observe_tail: bool, depth: usize) {
        if depth == 128 {
            self.unsupported = true;
            return;
        }
        let depth = depth + 1;
        for (n, &sid) in body.iter().enumerate() {
            if self.unsupported {
                break;
            }
            let observe = n + 1 != body.len() || observe_tail;
            let arena = &self.c.program.arena;
            match arena.get_stmt(sid).0 {
                Stmt::Expr(value) => self.expr(*value, observe, depth),
                Stmt::Assign { target, op, value } => {
                    let discard =
                        *op == AssignOp::Set && matches!(arena.get_expr(*target).0, Expr::Ident(n) if n == "_");
                    self.expr(*target, false, depth);
                    self.expr(*value, discard || scalar(self.c, self.c.ty_of(*target)), depth);
                }
                Stmt::IncDec { target, .. } => self.expr(*target, false, depth),
                Stmt::DeclVar { name, value, .. } => {
                    if let Some(value) = value {
                        let copied = self.c.stmt_var_ty.get(&sid).is_some_and(|&ty| scalar(self.c, ty));
                        self.expr(*value, copied, depth);
                    }
                    self.block_name(name);
                }
                Stmt::UseBind { name, value } => {
                    self.expr(*value, false, depth);
                    self.block_name(name);
                }
                Stmt::Return(value) => {
                    if let Some(value) = value {
                        self.expr(*value, scalar(self.c, self.sig.ret), depth);
                    }
                }
                Stmt::Fail(_) => {
                    if let Some(&value) = arena.fail_payloads.get(&sid) {
                        self.expr(value, false, depth);
                    }
                }
                Stmt::Guard { cond, action } => {
                    self.expr(*cond, true, depth);
                    if let GuardAction::Return(Some(value)) = action {
                        self.expr(*value, scalar(self.c, self.sig.ret), depth);
                    }
                    if let Some(&value) = arena.fail_payloads.get(&sid) {
                        self.expr(value, false, depth);
                    }
                }
                Stmt::If {
                    cond_bind,
                    cond,
                    then_body,
                    elifs,
                    else_body,
                } => {
                    if cond_bind.is_some() || elifs.iter().any(|(bind, _, _)| bind.is_some()) {
                        self.unsupported = true;
                        break;
                    }
                    self.expr(*cond, true, depth);
                    self.block(then_body, observe, depth);
                    for (_, c, b) in elifs {
                        self.expr(*c, true, depth);
                        self.block(b, observe, depth);
                    }
                    self.block(else_body, observe, depth);
                }
                Stmt::While { bind, cond, invs, body } => {
                    if bind.is_some() || !invs.is_empty() {
                        self.unsupported = true;
                        break;
                    }
                    self.expr(*cond, true, depth);
                    self.block(body, true, depth);
                }
                Stmt::ForRange {
                    var,
                    start,
                    end,
                    filter,
                    invs,
                    body,
                    ..
                } => {
                    if !invs.is_empty() {
                        self.unsupported = true;
                        break;
                    }
                    self.block_name(var);
                    self.expr(*start, true, depth);
                    self.expr(*end, true, depth);
                    if let Some(filter) = filter {
                        self.expr(*filter, true, depth);
                    }
                    self.block(body, true, depth);
                }
                Stmt::Match { scrut, arms } => self.match_arms(*scrut, arms, observe, depth),
                Stmt::Break | Stmt::Continue => {}
                Stmt::ForIter { idx_var, var, iter, filter, invs, body } => {
                    if !invs.is_empty() {
                        self.unsupported = true;
                        break;
                    }
                    self.block_name(var);
                    if let Some(index) = idx_var {
                        self.block_name(index);
                    }
                    self.expr(*iter, false, depth);
                    if let Some(filter) = filter {
                        self.expr(*filter, true, depth);
                    }
                    self.block(body, true, depth);
                }
                Stmt::Defer(_)
                | Stmt::Trust { .. }
                | Stmt::With(_)
                | Stmt::Unpack { .. } => self.unsupported = true,
            }
        }
    }
}

impl ScalarProjections {
    pub(in crate::check::scfg) fn scalar_projection_only(&self, function_id: FnId, formal_index: usize) -> bool {
        self.0.binary_search(&(function_id.0, formal_index)).is_ok()
    }
}
