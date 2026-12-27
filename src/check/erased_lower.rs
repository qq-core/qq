//! Build fully typed, private adapters before computing safety summaries.
//! Keeping dispatch visible as an ordinary indirect call preserves transitive
//! global writes from the target and the concrete environment's destructor.
use super::collect::Checker;
use super::erased::Helper;
use super::fx::NO_TY;
use super::*;

impl Checker<'_> {
    pub(super) fn materialize_erased(&mut self, arena: &mut Arena) {
        self.prepare_erased();
        for (fid, helper) in std::mem::take(&mut self.erased.bodies) {
            let span = self.fns[fid.0 as usize].span;
            let mut b = Body { ck: self, arena, fid, span };
            match helper {
                Helper::Dispatch(sid, slot) => b.dispatch(sid, slot),
                Helper::Invoke(target, wrapper) => b.invoke(target, wrapper),
                Helper::Destroy(ty, close) => b.destroy(ty, close),
                Helper::Pack(invoke, destroy) => b.pack(invoke, destroy),
                Helper::FnThunk(target, contract) => b.fn_thunk(target, contract),
                Helper::ReadCallback(raw) => {
                    let value = b.param(0);
                    b.unpack_result(value, raw);
                }
            }
        }
        for (id, thunk) in std::mem::take(&mut self.erased.fn_sites) {
            arena.exprs[id.0 as usize].0 = Expr::Lambda { params: Vec::new(), body: Vec::new(), move_captures: false };
            self.expr_res.insert(id, ExprRes::Closure { thunk, captures: Vec::new() });
        }
        for (id, concrete, pack) in std::mem::take(&mut self.erased.conversions) {
            self.wrap_value(arena, id, concrete, pack);
        }
    }

    // Capture analysis and indirect summaries use the original lambda and result type.
    // Only switch to the physical callback signatures after those checks have finished.
    pub(super) fn finish_callbacks(&mut self, arena: &mut Arena) {
        for (fid, target, call, ty) in std::mem::take(&mut self.erased.callback_packs) {
            let tags = self.callback_tags(ty).unwrap().clone();
            let f = &self.fns[target.0 as usize];
            let (span, ret) = (self.fns[fid.0 as usize].span, f.ret);
            if !f.fits_callback_errors(self.types.get(ty)) {
                self.diags.error("E116", span, "callback errors are outside the declared error set");
                continue;
            }
            if f.fallible { self.set_expr_err(call, f.errs.clone()); }
            let raw = self.callback_result(ret, &tags, span);
            self.fns[fid.0 as usize].ret = raw;
            self.fn_bodies[fid.0 as usize].4.clear();
            Body { ck: self, arena, fid, span }.pack_result(call, ret, &tags);
        }
        for (id, (target, adapter)) in std::mem::take(&mut self.erased.callback_sites) {
            if let Some(ExprRes::Closure { thunk, .. } | ExprRes::FnVal(thunk)) = self.expr_res.get_mut(&id)
                && *thunk == target {
                self.fn_values.callback_targets.insert(adapter, target);
                *thunk = adapter;
            }
        }
        for (id, callee, raw, result, reader) in std::mem::take(&mut self.erased.read_sites) {
            self.expr_ty[callee.0 as usize] = raw;
            self.wrap_value(arena, id, result, reader);
        }
    }

    fn wrap_value(&mut self, arena: &mut Arena, id: ExprId, concrete: TyId, pack: FnId) {
        // Leave source ownership checks on the original, concrete argument.
        let span = arena.get_expr(id).1;
        let name = self.fns[pack.0 as usize].name.clone();
        let callee = arena.expr(Expr::Ident(name), span);
        self.expr_ty.push(NO_TY);
        self.expr_has_err.push(false);
        self.expr_res.insert(callee, ExprRes::Fn(pack));
        let child = ExprId(arena.exprs.len() as u32);
        let call = Expr::Call { callee, type_args: vec![], args: vec![CallArg { name: None, value: child }] };
        let old = std::mem::replace(&mut arena.exprs[id.0 as usize].0, call);
        arena.expr(old, span);
        self.expr_ty[id.0 as usize] = self.fns[pack.0 as usize].ret;
        self.expr_ty.push(concrete);
        self.expr_has_err.push(false);
        if let Some(res) = self.expr_res.insert(id, ExprRes::Fn(pack)) { self.expr_res.insert(child, res); }
        if let Some(order) = self.call_arg_order.remove(&id) { self.call_arg_order.insert(child, order); }
    }
}

struct Body<'a, 'b> {
    ck: &'a mut Checker<'b>,
    arena: &'a mut Arena,
    fid: FnId,
    span: Span,
}

impl Body<'_, '_> {
    fn expr(&mut self, e: Expr, ty: TyId, res: Option<ExprRes>) -> ExprId {
        let id = self.arena.expr(e, self.span);
        self.ck.expr_ty.push(ty);
        self.ck.expr_has_err.push(false);
        if let Some(r) = res { self.ck.expr_res.insert(id, r); }
        id
    }

    fn stmt(&mut self, stmt: Stmt) -> StmtId {
        let id = self.arena.stmt(stmt, self.span);
        self.ck.fn_bodies[self.fid.0 as usize].4.push(id);
        id
    }

    fn local(&mut self, name: String, ty: TyId) -> ExprId {
        self.expr(Expr::Ident(name.clone()), ty, Some(ExprRes::Local(name)))
    }

    fn param(&mut self, i: usize) -> ExprId {
        let (name, ty, _) = self.ck.fns[self.fid.0 as usize].params[i].clone();
        self.local(name, ty)
    }

    fn field(&mut self, sid: StructId, slot: usize) -> ExprId {
        let f = &self.ck.types.structs[sid.0 as usize].fields[slot];
        self.expr(Expr::Ident(f.name.clone()), f.ty, Some(ExprRes::SelfField(sid, slot)))
    }

    fn cast(&mut self, inner: ExprId, ty: TyId) -> ExprId {
        let target = TypeExpr::Named(format!("__rf${}", ty.0));
        self.expr(Expr::Cast { inner, ty: target }, ty, None)
    }

    fn call(&mut self, callee: ExprId, values: Vec<ExprId>, ty: TyId, res: Option<ExprRes>) -> ExprId {
        let args = values.into_iter().map(|value| CallArg { name: None, value }).collect();
        self.expr(Expr::Call { callee, type_args: vec![], args }, ty, res)
    }

    fn builtin(&mut self, op: Builtin, args: Vec<ExprId>, result: TyId) -> ExprId {
        let callee = self.expr(Expr::Ident("__builtin$".into()), NO_TY, Some(ExprRes::Builtin(op)));
        self.call(callee, args, result, Some(ExprRes::Builtin(op)))
    }

    fn exec(&mut self, op: Builtin, args: Vec<ExprId>) {
        let call = self.builtin(op, args, self.ck.types.void);
        self.stmt(Stmt::Expr(call));
    }

    fn dispatch(&mut self, sid: StructId, slot: usize) {
        let callee = self.field(sid, slot);
        let env = self.field(sid, 0);
        let ptr_ty = self.ck.expr_ty[callee.0 as usize];
        let Ty::FnPtr { params, ret, .. } = self.ck.types.get(ptr_ty) else { unreachable!() };
        let (marker, n, ret) = (params[0], params.len() - 1, *ret);
        let mut args = vec![self.cast(env, marker)];
        args.extend((0..n).map(|i| self.param(i)));
        let call = self.call(callee, args, ret, None);
        if self.ck.fns[self.fid.0 as usize].fallible {
            self.unpack_result(call, ret);
        } else {
            self.stmt(Stmt::Expr(call));
        }
    }

    fn invoke(&mut self, target: FnId, wrapper: TyId) {
        let f = &self.ck.fns[target.0 as usize];
        let (sid, name, ret, n) = (f.recv.unwrap(), f.name.clone(), f.ret, f.params.len());
        let concrete = self.ck.types.intern(Ty::Struct(sid));
        let ptr = self.ck.types.ptr(false, concrete);
        let env = self.param(0);
        let recv = self.cast(env, ptr);
        let method = ExprRes::MethodCall { recv, func: target };
        let callee = self.expr(Expr::Field { base: recv, name }, NO_TY, Some(method.clone()));
        let args = (1..=n).map(|i| self.param(i)).collect();
        let call = self.call(callee, args, ret, Some(method));
        if let Some(errors) = self.ck.invoke_errors(wrapper).cloned() {
            let concrete = &self.ck.fns[target.0 as usize];
            if concrete.fallible { self.ck.set_expr_err(call, concrete.errs.clone()); }
            self.pack_result(call, ret, &errors);
        } else {
            self.stmt(Stmt::Expr(call));
        }
    }

    fn bind(&mut self, name: &str, ty: TyId, value: ExprId) {
        let id = self.stmt(Stmt::DeclVar {
            name: name.into(), ty: Some(TypeExpr::Named(format!("__rf${}", ty.0))), value: Some(value),
        });
        self.ck.stmt_var_ty.insert(id, ty);
    }

    // Only one value is live. Every other optional field is absent, including
    // the success field on failure and all payload fields on success.
    fn outcome(&mut self, result: TyId, status: usize, code: usize, active: Option<(usize, ExprId)>) -> ExprId {
        let code = self.expr(Expr::Int(code as u64), self.ck.types.u64_, None);
        let Ty::Struct(sid) = *self.ck.types.get(result) else { return code };
        let n = self.ck.types.structs[sid.0 as usize].fields.len();
        let fields = (0..n).map(|i| {
            let ty = self.ck.types.structs[sid.0 as usize].fields[i].ty;
            let value = if i == status { code }
                else if let Some((slot, expr)) = active && slot == i { expr }
                else { self.expr(Expr::None, ty, Some(ExprRes::None)) };
            LitField { name: None, name_start: 0, value }
        }).collect();
        self.expr(Expr::StructLit { ty: None, fields }, result, None)
    }

    // Ordinals are private to this signature. A handler returns immediately
    // so an owning payload moves exactly once into the adapter result.
    fn pack_result(&mut self, call: ExprId, ret: TyId, errors: &ErrSet) {
        let result = self.ck.fns[self.fid.0 as usize].ret;
        let status = usize::from(ret != self.ck.types.void);
        let resolved = if self.ck.expr_has_err[call.0 as usize] {
            let payloads = errors.payload_types();
            let mut arms = Vec::new();
            for (i, tag) in errors.iter().enumerate() {
                if !self.ck.expr_err[&call].contains(tag) { continue; }
                let active = errors.payload(tag).map(|ty| {
                    let slot = status + 1 + payloads.iter().position(|&p| p == ty).unwrap();
                    (slot, self.local("payload".into(), ty))
                });
                let value = self.outcome(result, status, i + 1, active);
                let exit = self.arena.stmt(Stmt::Return(Some(value)), self.span);
                let bind = active.map(|_| "payload".to_owned());
                arms.push(CatchArm { tags: vec![tag.clone()], is_payload: bind.is_some(), bind, body: vec![exit] });
            }
            self.expr(Expr::Catch { inner: call, arms, propagate: false }, ret, None)
        } else { call };
        let value = if ret == self.ck.types.void {
            self.stmt(Stmt::Expr(resolved));
            None
        } else {
            self.bind("value", ret, resolved);
            Some((0, self.local("value".into(), ret)))
        };
        let value = self.outcome(result, status, 0, value);
        self.stmt(Stmt::Expr(value));
    }

    fn part(&mut self, result: TyId, slot: usize) -> ExprId {
        let base = self.local("out".into(), result);
        let Ty::Struct(sid) = *self.ck.types.get(result) else { return base };
        let field = &self.ck.types.structs[sid.0 as usize].fields[slot];
        self.expr(Expr::Field { base, name: field.name.clone() }, field.ty, Some(ExprRes::FieldAccess(sid, slot)))
    }

    // Tags with the same payload type share a field and use the ordinal to
    // select a tag. A bare tag has no field to test in a void function.
    fn failure_group(&mut self, result: TyId, errors: &ErrSet, ty: Option<TyId>, status: usize) -> Vec<StmtId> {
        let mut tags = errors.iter().enumerate().filter(|(_, tag)| errors.payload(tag) == ty).peekable();
        let mut body = Vec::new();
        while let Some((i, tag)) = tags.next() {
            let action = if (ty.is_some() || status != 0) && tags.peek().is_none() {
                Stmt::Fail(tag.clone())
            } else {
                let lhs = self.part(result, status);
                let rhs = self.expr(Expr::Int(i as u64 + 1), self.ck.types.u64_, None);
                let cond = self.expr(Expr::Binary { op: BinOp::Ne, lhs, rhs }, self.ck.types.bool_, None);
                Stmt::Guard { cond, action: GuardAction::Fail(tag.clone()) }
            };
            let id = self.arena.stmt(action, self.span);
            if let Some(ty) = ty {
                let payload = self.local("payload".into(), ty);
                self.arena.fail_payloads.insert(id, payload);
            }
            body.push(id);
        }
        body
    }

    fn unpack_result(&mut self, call: ExprId, result: TyId) {
        // A signature in an earlier field may have interned the outcome
        // before the success record had its final size and alignment.
        if let Ty::Struct(sid) = *self.ck.types.get(result) { self.ck.layout_inline_record(sid); }
        let f = &self.ck.fns[self.fid.0 as usize];
        let (ret, errors) = (f.ret, f.errs.clone());
        self.bind("out", result, call);
        let status = usize::from(ret != self.ck.types.void);
        for (i, ty) in errors.payload_types().into_iter().enumerate() {
            let cond = self.part(result, status + 1 + i);
            let then_body = self.failure_group(result, &errors, Some(ty), status);
            let branch = self.stmt(Stmt::If {
                cond_bind: Some("payload".into()), cond, then_body, elifs: vec![], else_body: vec![],
            });
            self.ck.stmt_var_ty.insert(branch, ty);
        }
        let failure = self.failure_group(result, &errors, None, status);
        if status == 0 {
            self.ck.fn_bodies[self.fid.0 as usize].4.extend(failure);
            return;
        }
        let cond = self.part(result, 0);
        let value = self.local("value".into(), ret);
        let tail = self.arena.stmt(Stmt::Return(Some(value)), self.span);
        let branch = self.stmt(Stmt::If {
            cond_bind: Some("value".into()), cond, then_body: vec![tail], elifs: vec![], else_body: failure,
        });
        self.ck.stmt_var_ty.insert(branch, ret);
    }

    fn fn_thunk(&mut self, target: FnId, contract: Option<TyId>) {
        let f = &self.ck.fns[target.0 as usize];
        let (name, ret, n) = (f.name.clone(), f.ret, f.params.len());
        let callee = self.expr(Expr::Ident(name), NO_TY, Some(ExprRes::Fn(target)));
        let first = self.ck.fns[self.fid.0 as usize].params.len() - n;
        let args = (first..first+n).map(|i| self.param(i)).collect();
        let call = self.call(callee, args, ret, Some(ExprRes::Fn(target)));
        self.stmt(Stmt::Expr(call));
        if let Some(ty) = contract { self.ck.erased.callback_packs.push((self.fid, target, call, ty)); }
    }

    fn destroy(&mut self, ty: TyId, close: Option<FnId>) {
        if close.is_some() {
            let ptr = self.ck.types.ptr(false, ty);
            let env = self.param(0);
            let value = self.cast(env, ptr);
            self.exec(Builtin::DropVal(close), vec![value]);
        }
        let env = self.param(0);
        self.exec(Builtin::Rt(RuntimeFn::Free), vec![env]);
    }

    fn pack(&mut self, invoke: FnId, destroy: FnId) {
        let f = &self.ck.fns[self.fid.0 as usize];
        let (ty, wrapper) = (f.params[0].1, f.ret);
        let Ty::Struct(sid) = *self.ck.types.get(wrapper) else { unreachable!() };
        let record = &self.ck.types.structs[sid.0 as usize];
        let [env, call, drop] = std::array::from_fn(|i| record.fields[i].ty);
        // An empty closure still needs a unique allocation with a valid address.
        let size = self.ck.types.layout(ty).size.max(1);
        let bytes = self.expr(Expr::Int(size), self.ck.types.u64_, None);
        let value = self.builtin(Builtin::Rt(RuntimeFn::Alloc), vec![bytes], env);
        self.bind("env", env, value);
        let ptr = self.local("env".into(), env);
        self.exec(Builtin::Assert, vec![ptr]);
        let ptr = self.local("env".into(), env);
        let inner = self.ck.types.ptr(false, ty);
        let dst = self.cast(ptr, inner);
        let source = self.param(0);
        self.exec(Builtin::Store, vec![dst, source]);
        let values = [
            self.local("env".into(), env),
            self.expr(Expr::Ident("__call$".into()), call, Some(ExprRes::FnVal(invoke))),
            self.expr(Expr::Ident("__free$".into()), drop, Some(ExprRes::FnVal(destroy))),
        ];
        let fields = values.into_iter().map(|value| LitField { name: None, name_start: 0, value }).collect();
        let result = self.expr(Expr::StructLit { ty: None, fields }, wrapper, None);
        self.stmt(Stmt::Expr(result));
    }
}
