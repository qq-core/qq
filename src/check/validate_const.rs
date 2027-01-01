//! Const storage policy shared by safety-analysis drivers.
use super::collect::Checker;
use super::fx::FxMap;
use super::safety_util::{contains_mut_ptr, is_channel_send, std_short_name};
use super::*;
use crate::span::EffectOrigin;

// A guard borrows its handle for its lifetime but locks separate storage.
// Channel methods synchronize access to the queue's slots.
pub(super) fn const_sync_call(types: &TypeArena, modules: &[Module], f: &FnSig, result: bool) -> bool {
    let Some(sid) = f.recv else { return false };
    let si = &types.structs[sid.0 as usize];
    let Some((module, name, args)) = &si.generic_origin else { return false };
    if *module != f.module || si.module != f.module || args.len() != 1 { return false; }
    match (std_short_name(modules, *module), name.as_str(), f.name.as_str()) {
        (Some("par"), "SharedLock", "lock") => result,
        (Some("par"), "SharedLock", method) if !result => {
            // These operations leave the handle intact. Only the locked value can change.
            matches!(method.split('$').next(), Some("set" | "with" | "with_mut" | "mutate" | "wait_while"))
        }
        (Some("sync"), "Chan", "recv" | "try_recv") => true,
        (Some("sync"), "Chan", name) => !result && (name == "shutdown" || is_channel_send(name)),
        _ => false,
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub(super) struct ConstFnFacts {
    pub returns: u64,
    pub writes: u64,
    pub exports: u64,
    pub receiver_export: bool,
}

#[derive(Default)]
pub(super) struct ConstFacts {
    pub fns: Vec<ConstFnFacts>,
}

impl ConstFacts {
    pub fn function(&self, fid: FnId) -> ConstFnFacts {
        self.fns.get(fid.0 as usize).copied().unwrap_or(ConstFnFacts {
            returns: u64::MAX, writes: u64::MAX, exports: u64::MAX, receiver_export: true,
        })
    }

    pub fn slot_readonly(&self, fid: FnId, slot: usize) -> bool {
        if slot >= 64 { return false; }
        let f = self.function(fid);
        (f.returns | f.writes | f.exports) & (1u64 << slot) == 0
    }
}

#[derive(Default)]
pub(super) struct ConstCtx {
    pub skip_checks: bool,
    pub in_defer: bool,
    pub enclosing_call: Option<ExprId>,
    pub fn_has_mem: bool,
    pub caller: Option<FnId>,
    pub global: Option<usize>,
    pub with_const: FxMap<String, bool>,
    pub locals: Vec<(String, bool)>,
}

impl ConstCtx {
    pub fn bind(&mut self, name: &str, readonly: bool) {
        if name != "_" { self.locals.push((name.to_owned(), readonly)); }
    }

    pub fn bound(&self, name: &str) -> bool { self.locals.iter().any(|(n, _)| n == name) }

    fn readonly(&self, name: &str) -> bool {
        self.locals.iter().rev().find(|(n, _)| n == name).is_some_and(|(_, c)| *c)
    }
}

#[derive(Default)]
pub(super) struct ConstDiagnostics(FxMap<u32, bool>);

impl ConstDiagnostics {
    pub fn contains(&self, id: &u32) -> bool { self.0.contains_key(id) }
    pub fn insert(&mut self, id: u32) -> bool { self.insert_report(id, false) }
    pub fn reports_owning_move(&self, id: u32) -> bool { self.0.get(&id) == Some(&true) }

    fn insert_report(&mut self, id: u32, owning_move: bool) -> bool {
        let std::collections::hash_map::Entry::Vacant(entry) = self.0.entry(id) else { return false };
        entry.insert(owning_move);
        true
    }
}

impl Checker<'_> {
    pub(super) fn emit_e114(&mut self, id: ExprId, span: Span, msg: String) {
        self.emit_const_value_error(id, span, msg, false);
    }

    pub(super) fn emit_const_value_error(&mut self, id: ExprId, span: Span, msg: String, owning_move: bool) {
        if self.seen_e114.insert_report(id.0, owning_move) { self.diags.error("E114", span, msg); }
    }

    // A block tail can be a statement even when its enclosing branch produces a value.
    fn const_tail_rooted(&self, arena: &Arena, body: &[StmtId], facts: &ConstFacts, cx: &ConstCtx) -> bool {
        let Some(&last) = body.last() else { return false };
        let tail = |b: &[StmtId]| self.const_tail_rooted(arena, b, facts, cx);
        match arena.get_stmt(last).0 {
            Stmt::Expr(e) => self.const_rooted(arena, *e, facts, cx),
            Stmt::If { then_body, elifs, else_body, .. } => tail(then_body)
                || tail(else_body) || elifs.iter().any(|(_, _, body)| tail(body)),
            Stmt::Match { arms, .. } => arms.iter().any(|arm| tail(&arm.body)),
            _ => false,
        }
    }

    #[inline]
    pub(super) fn directly_const(&self, id: ExprId, addr: bool) -> bool {
        self.readonly_places.contains(&id) || self.const_arr_exprs.contains(&id)
            || (!addr && self.is_ty(id, |t| matches!(t, Ty::Ptr { is_const: true, .. } | Ty::Slice { is_const: true, .. } | Ty::Str)))
    }

    // Follow result paths. A method may return fresh storage from a const receiver.
    pub(super) fn const_rooted(&self, arena: &Arena, mut id: ExprId, facts: &ConstFacts, cx: &ConstCtx) -> bool {
        let rooted = |e| self.const_rooted(arena, e, facts, cx);
        let tail = |body: &[StmtId]| self.const_tail_rooted(arena, body, facts, cx);
        let mut addr = false;
        loop {
            if self.directly_const(id, addr) { return true; }
            addr = false;
            match self.expr_res.get(&id) {
                Some(ExprRes::ConstArray(_)) => return true,
                Some(ExprRes::WithField(key, ..)) => {
                    if let Some(&readonly) = cx.with_const.get(key) { return readonly; }
                    let Some(fid) = cx.caller else { return false };
                    return self.fns[fid.0 as usize].params.iter().rfind(|(name, _, fields)| *fields && name == key)
                        .is_some_and(|(_, ty, _)| matches!(self.types.get(*ty), Ty::Ptr { is_const: true, .. }));
                }
                Some(ExprRes::Local(name)) if cx.readonly(name) => return true,
                _ => {}
            }
            match arena.get_expr(id).0 {
                Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Deref(base) | Expr::Try(base)
                | Expr::Slice { base, .. } | Expr::Cast { inner: base, .. } => id = *base,
                Expr::AddrOf(base) => { id = *base; addr = true; }
                Expr::Call { .. } => match self.expr_res.get(&id) {
                    Some(ExprRes::MethodCall { recv, func }) if facts.function(*func).returns & 1 != 0
                        && !const_sync_call(&self.types, self.mod_meta(), &self.fns[func.0 as usize], true) => {
                        id = *recv;
                    }
                    Some(ExprRes::IfaceCall { recv, iface, method }) => return rooted(*recv)
                        && self.const_iface_receiver(facts, *iface, *method, true),
                    _ => return false,
                },
                Expr::Coalesce { lhs, rhs } => return rooted(*lhs) || rooted(*rhs),
                Expr::IfExpr { then_body, elifs, else_body, .. } => return tail(then_body)
                    || tail(else_body) || elifs.iter().any(|(_, _, body)| tail(body)),
                Expr::MatchExpr { arms, .. } => return arms.iter().any(|arm| tail(&arm.body)),
                Expr::Catch { inner, arms, .. } => return rooted(*inner) || arms.iter().any(|arm| tail(&arm.body)),
                _ => return false,
            }
        }
    }

    pub(super) fn const_writes_receiver(&self, facts: &ConstFacts, func: FnId) -> bool {
        let f = facts.function(func);
        let safe_swap = self.cell_method_elem(func, "Cell", "swap")
            .is_some_and(|elem| !contains_mut_ptr(&self.types, elem, &mut Vec::new()));
        f.writes & 1 != 0 || (!safe_swap && f.receiver_export)
    }

    pub(super) fn const_iface_receiver(&self, facts: &ConstFacts, iface: IfaceId, method: usize, returns: bool) -> bool {
        let mut known = false;
        let mut affects = |fid| {
            known = true;
            if returns { facts.function(fid).returns & 1 != 0 } else { self.const_writes_receiver(facts, fid) }
        };
        for (iid, _, fns) in &self.vtables {
            if *iid == iface && affects(fns[method]) { return true; }
        }
        for i in 0..self.types.structs.len() {
            if let Some(fns) = self.struct_impls_iface(StructId(i as u32), iface)
                && affects(fns[method]) { return true; }
        }
        !known
    }

    pub(super) fn const_note_std_recv_mem(&mut self, arena: &Arena, recv: ExprId, cx: &ConstCtx) {
        if cx.skip_checks { return; }
        if let Some(caller) = cx.caller {
            let from_mod = self.fns[caller.0 as usize].module;
            if self.is_foreign_std_field_target(arena, from_mod, recv) {
                self.fns[caller.0 as usize].inferred_effects = self.fns[caller.0 as usize].inferred_effects.union(Effects::MEM);
                self.std_recv_mem_sites.entry(caller.0 as usize).or_insert(recv);
            }
        } else if let Some(gi) = cx.global {
            let g = &self.globals[gi];
            let (gmod, gspan, gname, ginit) = (g.module, g.span, g.name.clone(), g.init);
            if self.is_foreign_std_field_target(arena, gmod, recv) {
                let origin = ginit.and_then(|e| self.blame_std_recv_in_expr(arena, gmod, e, recv));
                self.diags.error("E105", gspan, Self::global_init_effect_message(&gname, "mem"));
                self.diags.items.last_mut().unwrap().origin = origin;
            }
        }
    }

    pub(super) fn const_check_std_recv_mem(&mut self, arena: &Arena, recv: ExprId, func: FnId,
        facts: &ConstFacts, cx: &ConstCtx, is_close: bool) {
        if cx.skip_checks { return; }
        let f = &self.fns[func.0 as usize];
        let side_eff = f.effective_effects().0 & (Effects::IO.0 | Effects::NET.0 | Effects::SYNC.0) != 0;
        let mut_ret = facts.function(func).returns & 1 != 0
            && contains_mut_ptr(&self.types, f.ret, &mut Vec::new());
        let no_empty = self.types.struct_id_of(self.expr_ty[recv.0 as usize])
            .is_some_and(|(sid, _)| self.is_foreign_std_no_empty(usize::MAX, sid));
        if is_close || self.const_writes_receiver(facts, func) || mut_ret || no_empty || side_eff {
            self.const_note_std_recv_mem(arena, recv, cx);
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn const_check_std_iface_recv_mem(&mut self, arena: &Arena, recv: ExprId, iface: IfaceId,
        method: usize, facts: &ConstFacts, cx: &ConstCtx, is_close: bool) {
        if cx.skip_checks { return; }
        let m = &self.types.ifaces[iface.0 as usize].methods[method];
        let mut_ret = self.const_iface_receiver(facts, iface, method, true)
            && contains_mut_ptr(&self.types, m.ret, &mut Vec::new());
        let side_eff = m.effects.0 & (Effects::IO.0 | Effects::NET.0 | Effects::SYNC.0) != 0;
        if is_close || self.const_iface_receiver(facts, iface, method, false) || mut_ret || side_eff {
            self.const_note_std_recv_mem(arena, recv, cx);
        }
    }

    // Only name a declaration when it returns the const pointer itself.
    fn const_receiver_return_site(&self, arena: &Arena, mut recv: ExprId) -> Option<Span> {
        while let Expr::Try(inner) = arena.get_expr(recv).0 {
            recv = *inner;
        }
        if !matches!(arena.get_expr(recv).0, Expr::Call { .. }) {
            return None;
        }
        let (ExprRes::Fn(fid) | ExprRes::MethodCall { func: fid, .. }) = self.expr_res.get(&recv)? else {
            return None;
        };
        let f = &self.fns[fid.0 as usize];
        matches!(self.types.get(f.ret), Ty::Ptr { is_const: true, .. }).then_some(f.span)
    }

    fn emit_const_receiver_error(&mut self, arena: &Arena, id: ExprId, recv: ExprId, msg: String) {
        if !self.seen_e114.insert(id.0) {
            return;
        }
        let origin = self.const_receiver_return_site(arena, recv).map(|span| EffectOrigin {
            span,
            reason: "This function returns a 'const' pointer. Get a mutable reference from the owner.".into(),
            chain: Vec::new(),
        });
        self.diags.error("E114", arena.get_expr(id).1, msg);
        self.diags.items.last_mut().unwrap().origin = origin;
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn const_check_method_call(&mut self, arena: &Arena, id: ExprId, recv: ExprId, func: FnId,
        facts: &ConstFacts, cx: &ConstCtx, is_close: bool) {
        self.const_check_std_recv_mem(arena, recv, func, facts, cx, is_close);
        if cx.skip_checks || cx.fn_has_mem || !self.const_rooted(arena, recv, facts, cx) { return; }
        let interior = const_sync_call(&self.types, self.mod_meta(), &self.fns[func.0 as usize], false);
        if is_close || (self.const_writes_receiver(facts, func) && !interior) {
            let method = &self.fns[func.0 as usize].name;
            let name = if self.is_owned_invoke(func) { "closure" }
                else { method.split_once('$').map_or(method.as_str(), |(base, _)| base) };
            self.emit_const_receiver_error(arena, id, recv,
                format!("cannot call mutating method '{name}' on 'const' receiver"));
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn const_check_iface_call(&mut self, arena: &Arena, id: ExprId, recv: ExprId, iface: IfaceId,
        method: usize, facts: &ConstFacts, cx: &ConstCtx, is_close: bool) {
        self.const_check_std_iface_recv_mem(arena, recv, iface, method, facts, cx, is_close);
        if !cx.skip_checks && !cx.fn_has_mem && self.const_rooted(arena, recv, facts, cx)
            && (is_close || self.const_iface_receiver(facts, iface, method, false)) {
            let name = &self.types.ifaces[iface.0 as usize].methods[method].name;
            self.emit_const_receiver_error(arena, id, recv,
                format!("cannot call mutating method '{name}' on 'const' receiver"));
        }
    }
}
