//! A direct call receives one typed destination per distinct error payload.
use crate::ast::{ExprId, StmtId};
use crate::check::{Checked, implicit::{Arm, Binding}};
use crate::mir::lower::{LowerCtx, Lowerer, RodataPool, Val, VarLoc};
use crate::mir::{Inst, Local, MBinOp, MirFn, Term};
use crate::types::{ErrSet, FnId, TyId, hash_err_tag};

pub(super) const UNSUPPORTED: &str = "typed error payloads are not yet supported in codegen/run";

// Only a propagating call may write through the caller's error destinations.
// A handler in a defer needs separate storage while a failure is in flight.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum ErrorFlow { Ignore, Catch, Forward }

pub(super) struct CallError {
    pub(super) tag: Local,
    pub(super) payload: Vec<(TyId, Local)>,
}

fn address(slots: &[(TyId, Local)], ty: TyId) -> Option<Local> {
    slots.iter().find(|s| s.0 == ty).map(|s| s.1)
}

// Only supported closed callable signatures use the ordinary tag ABI.
pub(super) fn check_runtime_types(c: &Checked) -> Result<bool, String> {
    let payloads = c.has_err_payloads();
    if c.unsupported_callable {
        let issue = if payloads { UNSUPPORTED } else {
            "open, empty or unresolved callback error sets are not yet supported in codegen/run"
        };
        return Err(issue.into());
    }
    if payloads && c.library_mode { return Err(UNSUPPORTED.into()); }
    Ok(payloads)
}

fn check_targets(c: &Checked, fns: &[MirFn]) -> Result<(), String> {
    // Synthesized calls (including implicit cleanup) and indirect calls lack a payload slot.
    let typed = |id: FnId| c.fns.get(id.0 as usize).is_some_and(|f| f.errs.has_payloads());
    for caller in fns {
        for inst in caller.blocks.iter().flat_map(|b| &b.insts) {
            match inst {
                Inst::FnAddr(_, id) if typed(*id) => return Err(UNSUPPORTED.into()),
                Inst::Call { func, args, err, .. } if typed(*func)
                    && (err.is_none() || args.len() != fns[func.0 as usize].params.len()) => {
                    return Err(UNSUPPORTED.into());
                }
                _ => {}
            }
        }
    }
    Ok(())
}

// The host has no payload parameters. Source calls continue to use the ordinary
// function id, while main and test drivers invoke these parameterless wrappers.
pub(super) fn entries(
    ctx: &LowerCtx<'_>, fns: &mut Vec<MirFn>, rodata: &mut RodataPool, mut main: Option<FnId>,
    tests: &mut [(String, FnId)], payloads: bool,
) -> Result<Option<FnId>, String> {
    if !payloads { return Ok(main); }
    check_targets(ctx.c, fns)?;
    for id in main.iter_mut().chain(tests.iter_mut().map(|(_, id)| id)) {
        let sig = &ctx.c.fns[id.0 as usize];
        if !sig.errs.has_payloads() { continue; }
        // Preserve the loader's source diagnostic for an invalid main signature.
        let has_value = sig.ret != ctx.c.types.void;
        if !sig.params.is_empty() || has_value && !ctx.c.types.is_int(sig.ret) { continue; }
        let mut l = Lowerer::new(ctx, sig, &[], rodata, Default::default());
        let mut args = Vec::new();
        let payload = l.payload_slots(None, sig.errs.payload_types(), &mut args, ErrorFlow::Ignore);
        let (tag, val) = (l.new_local(), has_value.then(|| l.new_local()));
        l.emit(Inst::Call { dst: val, err: Some(tag), func: *id, args });
        l.drop_payloads(&sig.errs, &CallError { tag, payload }, &[]);
        l.terminate(Term::Return { val, err: Some(tag) });
        let mut entry = l.finish_fn(format!("__qq_entry_{}", id.0), has_value)?;
        entry.id = FnId(fns.len() as u32);
        *id = entry.id;
        fns.push(entry);
    }
    Ok(main)
}

impl Lowerer<'_> {
    // A defer or postcondition is emitted at each exit but the stack estimate
    // counts each source site once. Reuse only its offset. A branch needs
    // its own address instruction, and nested handlers keep distinct slots.
    fn payload_loc(&mut self, site: Option<ExprId>, arm: Option<(usize, &str)>, ty: TyId) -> VarLoc {
        let Some(id) = site else { return VarLoc::Slot(self.alloc_slot_ty(ty), ty) };
        let key = (id, arm.map(|(index, _)| index), ty);
        let loc = if let Some(&off) = self.payload_scratch.get(&key) {
            VarLoc::Slot(off, ty)
        } else {
            let needs_slot = arm.is_none_or(|(_, name)| self.addr_taken.contains(name));
            let loc = self.alloc_var_loc(ty, needs_slot);
            if let VarLoc::Slot(off, _) = loc { self.payload_scratch.insert(key, off); }
            loc
        };
        if let Some((_, name)) = arm { self.scopes.last_mut().unwrap().insert(name.to_owned(), loc); }
        loc
    }

    pub(super) fn payload_slots(
        &mut self, site: Option<ExprId>, types: Vec<TyId>, args: &mut Vec<Local>, flow: ErrorFlow,
    ) -> Vec<(TyId, Local)> {
        let mut slots = Vec::with_capacity(types.len());
        for ty in types {
            let addr = if flow == ErrorFlow::Forward && let Some(dst) = address(&self.payload_dst, ty) {
                dst
            } else {
                let loc = self.payload_loc(site, None, ty);
                self.var_addr(loc)
            };
            slots.push((ty, addr));
            args.push(addr);
        }
        slots
    }

    pub(super) fn emit_fail(&mut self, sid: StmtId, tag: &str) {
        if let Some(&e) = self.c.program.arena.fail_payloads.get(&sid) {
            let ty = self.c.ty_of(e);
            let Some(dst) = address(&self.payload_dst, ty) else { self.invalid_payload = true; return };
            let Some(value) = self.lower_expr_ok(e) else { return };
            self.store_val(dst, value, ty);
        }
        let tag = self.const_u64(u64::from(hash_err_tag(tag)));
        self.emit_return_err(tag);
    }

    pub(super) fn bind_payload(&mut self, key: Arm, name: &str, ty: Option<TyId>, error: &CallError) {
        if let Some(ty) = ty && let Some(src) = address(&error.payload, ty) {
            let loc = self.payload_loc(Some(key.0), Some((key.1, name)), ty);
            let value = self.read_addr(src, ty);
            self.write_var(loc, value, ty);
            self.bind_drop(Binding::Catch(key), loc);
        } else {
            self.invalid_payload = true;
        }
    }

    pub(super) fn tag_hit<'a>(&mut self, el: Local, tags: impl Iterator<Item = &'a String>) -> Option<Local> {
        let mut hit = None;
        for tag in tags {
            let tc = self.const_u64(u64::from(hash_err_tag(tag)));
            let eq = self.bin(MBinOp::Eq, el, tc);
            hit = Some(hit.map_or(eq, |prev| self.bin(MBinOp::Or, prev, eq)));
        }
        hit
    }

    // Tags of the same type share a slot. Only the active tag initialized it.
    pub(super) fn discard_payload(&mut self, id: ExprId, error: &CallError, tags: &[String]) {
        if error.payload.is_empty() { return; }
        if let Some(set) = self.c.expr_err.get(&id) { self.drop_payloads(set, error, tags); }
    }

    fn drop_payloads(&mut self, set: &ErrSet, error: &CallError, tags: &[String]) {
        for &(ty, addr) in &error.payload {
            let Some(method) = self.c.drops.call(ty) else { continue };
            let owns = |t: &String| set.payload(t) == Some(ty);
            let flag = if !tags.is_empty() && tags.iter().all(owns) {
                None
            } else if tags.is_empty() && !set.is_empty() && set.iter().all(owns) {
                Some(error.tag)
            } else {
                let hits = set.iter().filter(|t| owns(t) && (tags.is_empty() || tags.contains(t)));
                let Some(hit) = self.tag_hit(error.tag, hits) else { continue };
                Some(hit)
            };
            self.run_drop(VarLoc::AddrRef(addr, ty), false, method, flag, false);
        }
    }

    pub(super) fn bind_catch_tag(&mut self, name: &str, el: Local, cands: &[String]) {
        let loc = self.bind_var_shadow(name, self.c.types.str_);
        if cands.len() == 1 {
            let s = self.make_str_lit(cands[0].as_bytes());
            self.write_var(loc, Val::Addr(s), self.c.types.str_);
            return;
        }
        let done_bb = self.new_block();
        for tag in cands {
            let tc = self.const_u64(u64::from(hash_err_tag(tag)));
            let eq = self.bin(MBinOp::Eq, el, tc);
            let (hit_bb, next_bb) = (self.new_block(), self.new_block());
            self.branch(eq, hit_bb, next_bb);
            self.switch_to(hit_bb);
            let s = self.make_str_lit(tag.as_bytes());
            self.write_var(loc, Val::Addr(s), self.c.types.str_);
            self.jump(done_bb);
            self.switch_to(next_bb);
        }
        let unk = self.make_str_lit(b"unknown");
        self.write_var(loc, Val::Addr(unk), self.c.types.str_);
        self.jump(done_bb);
        self.switch_to(done_bb);
    }
}
