//! Check worst-case stack usage under `--stack-limit N` (E136).
//!
//! Each frame starts with 16 bytes for the saved frame and link registers.
//! Round the frame up to 16 bytes after accounting for these costs.
//! - Aligned storage for non-void locals, including loop indices, bindings and pattern payloads.
//! - Non-scalar temporaries and discarded values, optional conversions and 16-byte string or slice headers.
//! - Non-scalar call results and the function's own non-scalar return value.
//! - Non-scalar or address-taken parameters and those beyond the first eight argument slots.
//!   A receiver takes the first slot. Error payloads spill once argument slots run out.
//!
//! Contracts, cleanup calls and global initializers contribute to the bound.
//! Workers passed to `thread_spawn` start independent call chains.
//! Builtin and extern frames contribute zero. Cycles and indirect calls emit E136.

mod entry;
mod expr;

use super::collect::Checker;
use super::fx::*;
use super::*;

#[derive(Default)]
struct FnInfo {
    cur: u64, ret_ty: TyId, callees: Vec<FnId>, seen_c: FxSet<FnId>,
    workers: Vec<FnId>,
    addr_taken: FxSet<String>, scopes: Vec<FxSet<String>>, indirect: Option<Span>,
}

impl FnInfo {
    fn add_callee(&mut self, id: FnId) {
        if self.seen_c.insert(id) {
            self.callees.push(id);
        }
    }

    fn in_scope(&self, n: &str) -> bool { self.scopes.iter().rev().any(|s| s.contains(n)) }
    fn def(&mut self, n: &str) { if n != "_" && let Some(t) = self.scopes.last_mut() { t.insert(n.to_string()); } }
}

struct DfsFrame { u: FnId, ci: usize, unb: bool, max_sub: u64, best_c: Option<FnId> }
impl DfsFrame {
    fn fold(&mut self, c: FnId, res: Option<u64>) {
        match res {
            None => self.unb = true,
            Some(v) if self.best_c.is_none() || v > self.max_sub => { self.max_sub = v; self.best_c = Some(c); }
            Some(_) => {}
        }
    }
}

struct Dfs<'a> {
    info: &'a [FnInfo], frames: &'a [u64], limit: u64, color: Vec<u8>,
    memo: Vec<Option<Option<u64>>>, next: Vec<Option<FnId>>,
    rep_cyc: FxSet<FnId>, rep_ind: FxSet<FnId>, roots: entry::Roots,
}

impl Checker<'_> {
    pub(super) fn check_stack_limit(&mut self, arena: &Arena) {
        let Some(limit) = self.stack_limit else { return };
        let nf = self.fns.len();
        let mut info: Vec<FnInfo> = (0..nf).map(|_| FnInfo { cur: 16, ret_ty: NO_TY, ..Default::default() }).collect();
        for (fid, _, reqs, ens, body) in &self.fn_bodies {
            let fi = fid.0 as usize;
            let mut root_s = FxSet::default();
            if self.fns[fi].recv.is_some() || self.fns[fi].recv_enum.is_some() { root_s.insert("self".into()); }
            for (pn, _, _) in &self.fns[fi].params { root_s.insert(pn.clone()); }
            let mut fi_info = FnInfo { cur: 16, ret_ty: self.fns[fi].ret, scopes: vec![root_s], ..Default::default() };
            for &r in reqs { self.scan_expr_stack(arena, r, &mut fi_info); }
            self.scan_stmts_stack(arena, body, &mut fi_info);
            for &e in ens {
                self.scan_expr_stack(arena, e, &mut fi_info);
            }
            if self.drops.helpers.contains_key(&self.fns[fi].id) {
                fi_info
                    .callees
                    .extend(self.eff_callees[fi].iter().map(|&(id, _, _)| FnId(id as u32)));
            }
            info[fi] = fi_info;
        }
        for owner in &self.drops.implicit.owners {
            if let Some(m) = owner.method {
                info[owner.caller.0 as usize].callees.push(m);
            }
        }
        let mut frames = vec![0u64; nf];
        for fi in 0..nf {
            let (sig, mut cur) = (&self.fns[fi], info[fi].cur);
            if sig.ret != NO_TY && sig.ret != self.types.void && !self.types.is_scalar(sig.ret) {
                self.add_stack_slot(&mut cur, sig.ret);
            }
            let receiver = usize::from(sig.recv.is_some() || sig.recv_enum.is_some());
            for (slot, (pn, pt, _)) in (receiver..).zip(sig.params.iter()) {
                if *pt != NO_TY && (!self.types.is_scalar(*pt) || slot >= 8 || info[fi].addr_taken.contains(pn)) {
                    self.add_stack_slot(&mut cur, *pt);
                }
            }
            let registers = 8usize.saturating_sub(receiver + sig.params.len());
            for _ in sig.errs.payload_types().iter().skip(registers) { self.add_stack_slot(&mut cur, self.types.u64_); }
            frames[fi] = align_up(cur, 16);
        }
        let mut d = Dfs {
            info: &info, frames: &frames, limit, color: vec![0; nf], memo: vec![None; nf], next: vec![None; nf],
            rep_cyc: FxSet::default(), rep_ind: FxSet::default(), roots: entry::Roots::default(),
        };
        self.check_stack_entries(arena, &mut d);
    }

    fn add_stack_slot(&self, cur: &mut u64, ty: TyId) {
        if ty == NO_TY || ty == self.types.void || ty == self.types.error { return; }
        let l = self.types.layout(ty);
        if l.size > 0 { *cur = align_up(*cur, l.align.max(1)).saturating_add(l.size); }
    }

    fn fmt_chain(&self, ids: &[FnId]) -> String {
        ids.iter().map(|id| self.fns[id.0 as usize].display_name(&self.types)).collect::<Vec<_>>().join(" -> ")
    }

    fn fmt_path(&self, start: FnId, next: &[Option<FnId>]) -> String {
        let (mut ids, mut cur) = (Vec::new(), Some(start));
        while let Some(id) = cur {
            ids.push(id);
            cur = next[id.0 as usize];
            if ids.len() > next.len() { break; }
        }
        self.fmt_chain(&ids)
    }

    fn enter_dfs(&mut self, u: FnId, d: &mut Dfs<'_>, work: &mut Vec<DfsFrame>) -> Option<Option<u64>> {
        let ui = u.0 as usize;
        if let Some(res) = d.memo[ui] { return Some(res); }
        if d.color[ui] == 1 {
            if d.rep_cyc.insert(u) {
                let pos = work.iter().position(|f| f.u == u).unwrap_or(0);
                let mut cyc: Vec<FnId> = work[pos..].iter().map(|f| f.u).collect();
                cyc.push(u);
                self.diags.error(
                    "E136",
                    self.fns[ui].span,
                    format!(
                        "unbounded stack usage: recursion cycle '{}' under --stack-limit {}",
                        self.fmt_chain(&cyc),
                        d.limit
                    ),
                );
            }
            return Some(None);
        }
        d.color[ui] = 1;
        d.roots.extend(d.info[ui].workers.iter().copied());
        let mut unb = false;
        if let Some(sp) = d.info[ui].indirect {
            unb = true;
            if d.rep_ind.insert(u) {
                let nm = self.fns[ui].display_name(&self.types);
                self.diags.error(
                    "E136",
                    sp,
                    format!(
                        "unbounded stack usage: indirect call in '{nm}' under --stack-limit {}",
                        d.limit
                    ),
                );
            }
        }
        work.push(DfsFrame { u, ci: 0, unb, max_sub: 0, best_c: None });
        None
    }

    fn dfs_stack(&mut self, root: FnId, d: &mut Dfs<'_>) -> Option<u64> {
        let mut work = Vec::new();
        if let Some(res) = self.enter_dfs(root, d, &mut work) { return res; }
        let mut last = None;
        while !work.is_empty() {
            let idx = work.len() - 1;
            let (u, ci) = (work[idx].u, work[idx].ci);
            let ui = u.0 as usize;
            if ci < d.info[ui].callees.len() {
                let c = d.info[ui].callees[ci];
                work[idx].ci = ci + 1;
                if let Some(res) = self.enter_dfs(c, d, &mut work) { work[idx].fold(c, res); }
            } else {
                let done = work.pop().unwrap();
                d.color[ui] = 2;
                let res = if done.unb {
                    None
                } else {
                    d.next[ui] = done.best_c;
                    Some(d.frames[ui].saturating_add(done.max_sub))
                };
                d.memo[ui] = Some(res);
                if let Some(p) = work.last_mut() { p.fold(done.u, res); } else { last = res; }
            }
        }
        last
    }

    #[inline]
    fn add_opt_coerce(&self, cur: &mut u64, from: TyId, to: TyId) {
        if to != NO_TY && from != NO_TY && from != to && matches!(self.types.get(to), Ty::Opt(_)) {
            self.add_stack_slot(cur, to);
        }
    }

    fn scan_coerced_expr(&self, arena: &Arena, id: ExprId, to: TyId, out: &mut FnInfo) {
        self.add_opt_coerce(&mut out.cur, self.expr_ty[id.0 as usize], to);
        self.scan_expr_stack(arena, id, out);
    }

    fn scan_block_stack(&self, arena: &Arena, stmts: &[StmtId], out: &mut FnInfo) {
        out.scopes.push(FxSet::default());
        self.scan_stmts_stack(arena, stmts, out);
        out.scopes.pop();
    }

    fn scan_stmts_stack(&self, arena: &Arena, stmts: &[StmtId], out: &mut FnInfo) {
        for &sid in stmts {
            if let Some(&e) = arena.fail_payloads.get(&sid) { self.scan_expr_stack(arena, e, out); }
            match arena.get_stmt(sid).0 {
                Stmt::DeclVar { name, value, .. } => {
                    let vt = self.stmt_var_ty.get(&sid).copied().unwrap_or(NO_TY);
                    self.add_stack_slot(&mut out.cur, vt);
                    out.def(name);
                    if let Some(e) = value {
                        self.scan_coerced_expr(arena, *e, vt, out);
                    }
                }
                Stmt::UseBind { name, value } => {
                    if let Some(&vt) = self.stmt_var_ty.get(&sid) {
                        self.add_stack_slot(&mut out.cur, vt);
                        if let Some(&cf) = self.stmt_close.get(&sid) {
                            out.add_callee(cf);
                        }
                    }
                    out.def(name);
                    self.scan_expr_stack(arena, *value, out);
                }
                Stmt::Unpack { names, value, shadow } => {
                    let vt = self.expr_ty[value.0 as usize];
                    self.add_stack_slot(&mut out.cur, vt);
                    if vt != NO_TY && let Ty::Struct(sid) = *self.types.get(vt) {
                        for (i, nm) in names.iter().enumerate() {
                            if nm != "_" && (*shadow || !out.in_scope(nm)) {
                                out.def(nm);
                                if let Some(f) = self.types.structs[sid.0 as usize].fields.get(i) {
                                    self.add_stack_slot(&mut out.cur, f.ty);
                                }
                            }
                        }
                    }
                    self.scan_expr_stack(arena, *value, out);
                }
                Stmt::With(e) => {
                    if self.stmt_with_key.contains_key(&sid) {
                        let et = self.expr_ty[e.0 as usize];
                        if et != NO_TY && !matches!(self.types.get(et), Ty::Ptr { .. }) {
                            self.add_stack_slot(&mut out.cur, et);
                        }
                    }
                    self.scan_expr_stack(arena, *e, out);
                }
                Stmt::Assign { target, op, value } => {
                    if *op == AssignOp::Set && let Expr::Ident(n) = arena.get_expr(*target).0 {
                        if n == "_" {
                            let vt = self.expr_ty[value.0 as usize];
                            if vt != NO_TY
                                && !self.types.is_scalar(vt)
                                && !matches!(arena.get_expr(*value).0, Expr::StructLit { .. } | Expr::ArrayLit(_))
                            {
                                self.add_stack_slot(&mut out.cur, vt);
                            }
                        } else if matches!(self.expr_res.get(target), Some(ExprRes::Local(_))) && !out.in_scope(n) {
                            self.add_stack_slot(&mut out.cur, self.expr_ty[target.0 as usize]);
                            out.def(n);
                        }
                    }
                    if !matches!(arena.get_expr(*target).0, Expr::Ident(n) if n == "_") {
                        self.add_opt_coerce(
                            &mut out.cur,
                            self.expr_ty[value.0 as usize],
                            self.expr_ty[target.0 as usize],
                        );
                    }
                    self.scan_expr_stack(arena, *target, out); self.scan_expr_stack(arena, *value, out);
                }
                Stmt::IncDec { target, .. } => self.scan_expr_stack(arena, *target, out),
                Stmt::Expr(e) => self.scan_expr_stack(arena, *e, out),
                Stmt::Return(Some(e)) => self.scan_coerced_expr(arena, *e, out.ret_ty, out),
                Stmt::Guard { cond, action } => {
                    self.scan_expr_stack(arena, *cond, out);
                    if let GuardAction::Return(Some(e)) = action {
                        self.scan_coerced_expr(arena, *e, out.ret_ty, out);
                    }
                }
                Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                    self.scan_if_stack(arena, cond_bind.as_deref(), sid, *cond, then_body, elifs, else_body, out);
                }
                Stmt::While { bind, cond, invs, body } => {
                    self.scan_expr_stack(arena, *cond, out);
                    out.scopes.push(FxSet::default());
                    if let Some(&vt) = self.stmt_var_ty.get(&sid) { self.add_stack_slot(&mut out.cur, vt); }
                    if let Some(n) = bind { out.def(n); }
                    for &iv in invs { self.scan_expr_stack(arena, iv, out); }
                    self.scan_stmts_stack(arena, body, out);
                    out.scopes.pop();
                }
                Stmt::ForRange { var, start, end, filter, invs, body, .. } => {
                    self.scan_expr_stack(arena, *start, out); self.scan_expr_stack(arena, *end, out);
                    out.scopes.push(FxSet::default());
                    if let Some(&vt) = self.stmt_var_ty.get(&sid) { self.add_stack_slot(&mut out.cur, vt); }
                    out.def(var);
                    for &e in filter.iter().chain(invs) { self.scan_expr_stack(arena, e, out); }
                    self.scan_stmts_stack(arena, body, out);
                    out.scopes.pop();
                }
                Stmt::ForIter { var, idx_var, iter, filter, invs, body } => {
                    self.scan_expr_stack(arena, *iter, out);
                    out.scopes.push(FxSet::default());
                    if let Some(&vt) = self.stmt_var_ty.get(&sid) { self.add_stack_slot(&mut out.cur, vt); }
                    out.def(var);
                    if let Some(iv) = idx_var { self.add_stack_slot(&mut out.cur, self.types.u64_); out.def(iv); }
                    if let Some(f) = filter { self.scan_expr_stack(arena, *f, out); }
                    for &iv in invs { self.scan_expr_stack(arena, iv, out); }
                    self.scan_stmts_stack(arena, body, out);
                    out.scopes.pop();
                }
                Stmt::Match { scrut, arms } => self.scan_match_stack(arena, *scrut, arms, out),
                Stmt::Defer(b) | Stmt::Trust { body: b, .. } => self.scan_block_stack(arena, b, out),
                _ => {}
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn scan_if_stack(
        &self,
        arena: &Arena,
        bind: Option<&str>,
        sid: StmtId,
        cond: ExprId,
        tb: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
        eb: &[StmtId],
        out: &mut FnInfo,
    ) {
        self.scan_expr_stack(arena, cond, out);
        out.scopes.push(FxSet::default());
        if let Some(n) = bind {
            let ct = self.expr_ty[cond.0 as usize];
            let vt = self.stmt_var_ty.get(&sid).copied().unwrap_or_else(|| {
                if ct != NO_TY {
                    self.types.unwrap_opt(ct).unwrap_or(ct)
                } else {
                    NO_TY
                }
            });
            self.add_stack_slot(&mut out.cur, vt);
            out.def(n);
        }
        self.scan_stmts_stack(arena, tb, out);
        out.scopes.pop();
        for (bn, ec, b) in elifs {
            self.scan_expr_stack(arena, *ec, out);
            out.scopes.push(FxSet::default());
            if let Some(n) = bn {
                let ct = self.expr_ty[ec.0 as usize];
                if ct != NO_TY { self.add_stack_slot(&mut out.cur, self.types.unwrap_opt(ct).unwrap_or(ct)); }
                out.def(n);
            }
            self.scan_stmts_stack(arena, b, out);
            out.scopes.pop();
        }
        self.scan_block_stack(arena, eb, out);
    }

    fn scan_pat_stack(&self, p: &Pattern, eid: EnumId, out: &mut FnInfo) {
        match p {
            Pattern::Variant { name, binds, .. } if !binds.is_empty() => {
                if let Some(vi) = self.types.enums[eid.0 as usize].variant_index(name) {
                    for (bn, (_, ft, _)) in binds
                        .iter()
                        .zip(self.types.enums[eid.0 as usize].variants[vi].fields.iter())
                    {
                        self.add_stack_slot(&mut out.cur, *ft);
                        out.def(bn);
                    }
                }
            }
            Pattern::Or(ps) => {
                let (base, mut mx) = (out.cur, out.cur);
                for x in ps { out.cur = base; self.scan_pat_stack(x, eid, out); mx = mx.max(out.cur); }
                out.cur = mx;
            }
            _ => {}
        }
    }

    fn scan_match_stack(&self, arena: &Arena, scrut: ExprId, arms: &[MatchArm], out: &mut FnInfo) {
        self.scan_expr_stack(arena, scrut, out);
        let st = self.expr_ty[scrut.0 as usize];
        for a in arms {
            out.scopes.push(FxSet::default());
            if st != NO_TY && let Some((eid, _)) = self.types.enum_id_of(st) { self.scan_pat_stack(&a.pat, eid, out); }
            self.scan_stmts_stack(arena, &a.body, out);
            out.scopes.pop();
        }
    }
}
