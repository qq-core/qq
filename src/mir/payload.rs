//! A direct call receives one typed destination per distinct error payload.
use crate::ast::{ExprId, StmtId};
use crate::check::{Checked, implicit::{Arm, Binding}};
use crate::mir::lower::{Lowerer, Val, VarLoc};
use crate::mir::{Inst, Local, MBinOp, MirFn};
use crate::types::{FnId, TyId, hash_err_tag};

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
    if !payloads { return Ok(false); }
    // The loader invokes tests and library exports without implicit arguments.
    if c.library_mode || c.fns.iter().any(|f| f.is_test && f.errs.has_payloads()) {
        return Err(UNSUPPORTED.into());
    }
    Ok(true)
}

pub(super) fn check_targets(c: &Checked, fns: &[MirFn], main: Option<FnId>, init: Option<FnId>) -> Result<(), String> {
    // Synthesized calls (including implicit cleanup) and indirect calls lack a payload slot.
    let typed = |id: FnId| c.fns[id.0 as usize].errs.has_payloads();
    if main.is_some_and(typed) { return Err(UNSUPPORTED.into()); }
    for caller in fns {
        for inst in caller.blocks.iter().flat_map(|b| &b.insts) {
            match inst {
                Inst::FnAddr(_, id) if typed(*id) => return Err(UNSUPPORTED.into()),
                Inst::Call { func, args, err, .. } if typed(*func)
                    && (init == Some(caller.id) || err.is_none() || args.len() != fns[func.0 as usize].params.len()) => {
                    return Err(UNSUPPORTED.into());
                }
                _ => {}
            }
        }
    }
    Ok(())
}

impl Lowerer<'_> {
    pub(super) fn payload_slots(
        &mut self, types: Vec<TyId>, args: &mut Vec<Local>, flow: ErrorFlow,
    ) -> Vec<(TyId, Local)> {
        let mut slots = Vec::with_capacity(types.len());
        for ty in types {
            let addr = if flow == ErrorFlow::Forward && let Some(dst) = address(&self.payload_dst, ty) {
                dst
            } else {
                let off = self.alloc_slot_ty(ty);
                self.stack_addr(off)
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
            let loc = self.bind_var_shadow(name, ty);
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
        let Some(set) = self.c.expr_err.get(&id) else { return };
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
