//! Lower independent moves of record fields to the usual typed unpack before
//! either ownership pass runs. Keep one evaluation and one cleanup per field.
use super::*;
use crate::ast::visit::Visit;
use crate::check::safety::thread::{is_uninit_struct, is_view_free_ty};

type ElseIf = (Option<String>, ExprId, Vec<StmtId>);

struct Local<'a> {
    name: &'a str,
    stmt: StmtId,
    source: ExprId,
    ty: TyId,
    projections: Vec<(ExprId, usize)>,
    moved: bool,
    keep: bool,
}

#[derive(Clone, Copy)]
enum Use { Move, Loan }

struct Scan<'a, 'c> {
    arena: &'a Arena,
    checker: &'a Checker<'c>,
    owners: &'a FxSet<TyId>,
    records: &'a FxSet<TyId>,
    ret: TyId,
    has_postcondition: bool,
    uses: FxMap<ExprId, Use>,
    locals: Vec<&'a str>,
    slots: Vec<Option<usize>>,
    plans: Vec<Local<'a>>,
    observed: bool,
    skip: bool,
}

impl<'a> Scan<'a, '_> {
    fn value(&mut self, id: ExprId, dest: TyId) {
        let c = self.checker;
        let ty = c.expr_ty[id.0 as usize];
        if ty == NO_TY { return; }
        let expr = self.arena.get_expr(id).0;
        // A view of a place observes its storage. A branch first materializes
        // its result, so its arms still transfer into the result type.
        match expr {
            Expr::Field { .. } | Expr::Index { .. } | Expr::Cast { .. }
                if dest != NO_TY && dest != ty && c.borrow_view(id, dest) => {
                self.uses.insert(id, Use::Loan);
            }
            Expr::Field { .. } if self.owners.contains(&ty) => { self.uses.insert(id, Use::Move); }
            Expr::Cast { inner, .. } => self.value(*inner, ty),
            Expr::IfExpr { then_body, elifs, else_body, .. } => self.tails(then_body, elifs, else_body, ty),
            Expr::MatchExpr { arms, .. } => for a in arms { self.tail(&a.body, ty); },
            Expr::Trust { body, .. } => self.tail(body, ty),
            Expr::Try(inner) => self.value(*inner, NO_TY),
            Expr::Coalesce { lhs, rhs } => {
                self.value(*lhs, NO_TY);
                self.value(*rhs, ty);
            }
            Expr::Catch { inner, arms, .. } => {
                self.value(*inner, NO_TY);
                for a in arms { self.tail(&a.body, ty); }
            }
            _ => {}
        }
    }

    fn tails(&mut self, first: &[StmtId], elifs: &[ElseIf], last: &[StmtId], dest: TyId) {
        self.tail(first, dest);
        for (_, _, body) in elifs { self.tail(body, dest); }
        self.tail(last, dest);
    }

    fn tail(&mut self, body: &[StmtId], dest: TyId) {
        let Some(&last) = body.last() else { return };
        match self.arena.get_stmt(last).0 {
            Stmt::Expr(v) => self.value(*v, dest),
            Stmt::If { then_body, elifs, else_body, .. } => self.tails(then_body, elifs, else_body, dest),
            Stmt::Match { arms, .. } => for a in arms { self.tail(&a.body, dest); },
            Stmt::Trust { body, .. } => self.tail(body, dest),
            _ => {}
        }
    }

    fn condition(&mut self, bound: bool, cond: ExprId, elifs: &[ElseIf]) {
        if bound { self.value(cond, NO_TY); }
        for (bind, e, _) in elifs {
            if bind.is_some() { self.value(*e, NO_TY); }
        }
    }

    fn payload(&mut self, scrut: ExprId, arms: &[MatchArm]) {
        let c = self.checker;
        let ty = c.expr_ty[scrut.0 as usize];
        if ty == NO_TY || !self.owners.contains(&ty) { return; }
        let Ty::Enum(e) = *c.types.get(ty) else { return };
        let info = &c.types.enums[e.0 as usize];
        let mut takes = false;
        for arm in arms {
            crate::check::patterns::bindings(&arm.pat, info, &mut |_, _, ty| takes |= self.owners.contains(&ty));
        }
        if takes { self.value(scrut, NO_TY); }
    }

    // Only track slots for candidate names. The visitor rolls back locals
    // at branch exits, and a new declaration may shadow the outer record.
    fn active(&mut self, name: &str) -> Option<&mut Local<'a>> {
        let i = self.locals.iter().rposition(|&n| n == name)?;
        self.plans.get_mut(self.slots[i]?)
    }

    fn push(&mut self, name: &'a str, plan: Option<usize>) {
        self.slots.truncate(self.locals.len());
        self.slots.push(plan);
        self.locals.push(name);
    }

    fn candidate(&mut self, id: StmtId) -> Option<(&'a str, ExprId, TyId)> {
        let stmt = self.arena.get_stmt(id).0;
        let c = self.checker;
        let ty = c.stmt_var_ty.get(&id).copied().unwrap_or(NO_TY);
        let (name, value) = match stmt {
            Stmt::Assign { target, op: AssignOp::Set, value } => {
                self.value(*value, if ty == NO_TY { c.expr_ty[target.0 as usize] } else { ty });
                let Some(ExprRes::Local(n)) = c.expr_res.get(target) else { return None };
                (n, *value)
            }
            Stmt::DeclVar { name, ty: hint, value: Some(v) } => {
                self.value(*v, ty);
                hint.as_ref()?;
                (name, *v)
            }
            Stmt::Return(Some(v)) | Stmt::Guard { action: GuardAction::Return(Some(v)), .. } => {
                self.value(*v, self.ret);
                return None;
            }
            Stmt::If { cond_bind, cond, elifs, .. } => {
                self.condition(cond_bind.is_some(), *cond, elifs);
                return None;
            }
            Stmt::Match { scrut, arms } => { self.payload(*scrut, arms); return None; }
            Stmt::Unpack { value, .. } | Stmt::Assign { op: AssignOp::QQ, value, .. } => {
                self.value(*value, NO_TY);
                return None;
            }
            Stmt::While { bind: Some(n), cond, invs, .. } => {
                self.value(*cond, NO_TY);
                if !invs.is_empty() { return None; }
                (n, *cond)
            }
            Stmt::Defer(_) | Stmt::UseBind { .. } | Stmt::With(_) => { self.skip = true; return None; }
            _ => return None,
        };
        if !self.records.contains(&ty) || name == "_" { return None; }
        let source = c.expr_ty[value.0 as usize];
        if source == NO_TY || matches!(self.arena.get_expr(value).0, Expr::Deref(_) | Expr::Index { .. }) {
            return None;
        }
        // The loop binding is out of scope in a postcondition.
        if matches!(stmt, Stmt::While { .. }) {
            if c.types.unwrap_opt(source) != Some(ty) { return None; }
        } else if source != ty || self.has_postcondition { return None; }
        Some((name, value, ty))
    }
}

impl<'a> Visit<'a> for Scan<'a, '_> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, name: &'a str) {
        if let Some(local) = self.active(name) { local.keep = true; }
    }
    fn unpack(&mut self, name: &'a str) { self.assign(name); }
    fn bind_typed(&mut self, name: &'a str, _: Option<&'a TypeExpr>) {
        if self.active(name).is_some() { self.push(name, None); }
    }

    fn block(&mut self, body: &[StmtId]) {
        for &id in body {
            if self.skip { return; }
            let Some((name, value, ty)) = self.candidate(id) else {
                self.walk_block(std::slice::from_ref(&id));
                continue;
            };
            // Resolve the initializer in its original scope.
            self.expr(value);
            let mark = self.locals.len();
            self.push(name, Some(self.plans.len()));
            self.plans.push(Local {
                name, stmt: id, source: value, ty, projections: Vec::new(), moved: false, keep: false,
            });
            if let Stmt::While { body, .. } = self.arena.get_stmt(id).0 {
                self.block(body);
                self.locals.truncate(mark);
            }
        }
    }

    fn expr(&mut self, id: ExprId) {
        if self.skip { return; }
        let c = self.checker;
        let expr = self.arena.get_expr(id).0;
        let resolved = c.expr_res.get(&id);
        let usage = self.uses.get(&id).copied();
        let loan = matches!(usage, Some(Use::Loan)) || matches!(resolved, Some(ExprRes::SlicePtr));
        match (expr, resolved) {
            (Expr::IfExpr { cond_bind, cond, elifs, .. }, _) => self.condition(cond_bind.is_some(), *cond, elifs),
            (Expr::MatchExpr { scrut, arms }, _) => self.payload(*scrut, arms),
            (Expr::Cast { inner, .. }, _) if c.borrow_view(*inner, c.expr_ty[id.0 as usize]) => {
                self.uses.insert(*inner, Use::Loan);
            }
            (Expr::Call { callee, args, .. }, _) => {
                let order = c.call_arg_order.get(&id);
                for (i, a) in args.iter().enumerate() {
                    let pi = order.and_then(|o| o.get(i)).copied().unwrap_or(i);
                    if let Some(dest) = c.call_param_type(*callee, resolved, pi) { self.value(a.value, dest); }
                }
                if !matches!(self.arena.get_expr(*callee).0, Expr::Ident(_)) { self.uses.insert(*callee, Use::Loan); }
            }
            (Expr::StructLit { fields, .. }, _) => {
                for (i, f) in fields.iter().enumerate() { self.value(f.value, c.struct_field_type(id, i, f)); }
            }
            (Expr::ArrayLit(values), _) => {
                for &v in values { self.value(v, c.array_element_type(id)); }
            }
            (Expr::Lambda { .. }, _) | (_, Some(ExprRes::Closure { .. } | ExprRes::Capture(..))) => {
                self.skip = true;
                return;
            }
            (Expr::Field { base, .. }, Some(ExprRes::FieldAccess(record, index)))
                if !self.observed && !loan && matches!(self.arena.get_expr(*base).0, Expr::Ident(_))
                && let Some(ExprRes::Local(name)) = c.expr_res.get(base)
                && let Some(local) = self.active(name)
                && c.expr_ty[base.0 as usize] == local.ty && c.types.get(local.ty) == &Ty::Struct(*record) =>
            {
                local.projections.push((id, *index));
                local.moved |= matches!(usage, Some(Use::Move));
                return;
            }
            (_, Some(ExprRes::Local(name))) => {
                if let Some(local) = self.active(name) { local.keep = true; }
            }
            _ => {}
        }
        // A receiver or a loan, even through a nested projection, could
        // observe the relative addresses of fields after unpacking.
        let outer = self.observed;
        self.observed |= loan || matches!(expr, Expr::AddrOf(_) | Expr::Slice { .. });
        self.children(expr);
        self.observed = outer;
    }
}

impl Checker<'_> {
    fn independent_fields(&self, ty: TyId) -> bool {
        let Ty::Struct(r) = *self.types.get(ty) else { return false };
        let record = &self.types.structs[r.0 as usize];
        !record.packed && !record.opaque && record.owned_invoke.is_none()
            && !record.fields.iter().any(|f| f.name == "_") && !self.explicit_close(ty)
            && !is_uninit_struct(&self.types, self.mod_meta(), r)
            && is_view_free_ty(&self.types, self.mod_meta(), ty, &mut Vec::new())
    }

    pub(super) fn materialize_fields(&mut self, arena: &mut Arena) {
        let reads = std::mem::take(&mut self.owned.field_reads);
        if reads.is_empty() || self.diags.has_errors() { return; }
        // Cleanup can depend on methods resolved after the original field lookup.
        let mut owners: FxSet<_> = reads.iter().map(|&(_, _, ty)| ty).collect();
        let mut payloads = Vec::new();
        for &ty in &owners {
            if let Ty::Enum(e) = *self.types.get(ty) {
                for v in &self.types.enums[e.0 as usize].variants {
                    payloads.extend(v.fields.iter().map(|f| f.1));
                }
            }
        }
        owners.extend(payloads);
        owners.retain(|&ty| ty != NO_TY && self.has_close(ty));
        if owners.is_empty() { return; }
        // Only walk bodies with an owning field on a splittable record.
        let mut records: FxSet<_> = reads.iter().filter(|row| owners.contains(&row.2)).map(|row| row.1).collect();
        records.retain(|&ty| self.independent_fields(ty));
        if records.is_empty() { return; }
        let mut seen = FxSet::default();
        for (fid, base, ty) in reads {
            if !records.contains(&base) || !owners.contains(&ty) || !seen.insert(fid)
                || self.owned.retired.contains(&fid) { continue; }
            let (_, _, _, ens, body) = &self.fn_bodies[fid.0 as usize];
            if body.is_empty() { continue; }
            let mut scan = Scan {
                arena, checker: self, owners: &owners, records: &records,
                ret: self.fns[fid.0 as usize].ret, has_postcondition: !ens.is_empty(),
                uses: FxMap::default(), locals: Vec::new(),
                slots: Vec::new(), plans: Vec::new(), observed: false, skip: false,
            };
            if scan.ret != self.types.void { scan.tail(body, scan.ret); }
            scan.block(body);
            if scan.skip { continue; }
            let plans: Vec<_> = scan.plans.into_iter().filter(|p| p.moved && !p.keep)
                .map(|p| (p.stmt, p.source, p.ty, p.name.to_owned(), p.projections)).collect();
            // A field initializer may now be a local from an earlier unpack.
            for (sid, source, ty, name, projections) in plans {
                if matches!(arena.get_expr(source).0, Expr::Field { .. }) { continue; }
                let Ty::Struct(r) = *self.types.get(ty) else { continue };
                let record = &self.types.structs[r.0 as usize];
                let names: Vec<_> = record.fields.iter().map(|f| format!("{name}.{}", f.name)).collect();
                for (id, field) in projections {
                    arena.exprs[id.0 as usize].0 = Expr::Ident(names[field].clone());
                    self.expr_res.insert(id, ExprRes::Local(names[field].clone()));
                }
                let (stmt, span) = arena.get_stmt(sid);
                if matches!(stmt, Stmt::While { .. }) {
                    let value = arena.expr(Expr::Ident(name.clone()), span);
                    self.expr_ty.push(ty);
                    self.expr_has_err.push(false);
                    self.expr_res.insert(value, ExprRes::Local(name));
                    let unpack = arena.stmt(Stmt::Unpack { names, value, shadow: true }, span);
                    let Stmt::While { body, .. } = &mut arena.stmts[sid.0 as usize].0 else { unreachable!() };
                    body.insert(0, unpack);
                } else {
                    arena.stmts[sid.0 as usize].0 = Stmt::Unpack { names, value: source, shadow: true };
                }
            }
        }
    }
}
