//! Keep one caller-owned payload word per direct call. The tag alone selects the arm.
use crate::ast::{Decl, StmtId};
use crate::check::Checked;
use crate::mir::lower::{Lowerer, Val};
use crate::mir::{Inst, Local, MBinOp, MirFn};
use crate::types::{FnId, hash_err_tag};
use std::collections::HashMap;

pub(super) const UNSUPPORTED: &str = "typed error payloads are not yet supported in codegen/run";

#[derive(Clone, Copy)]
pub(super) struct CallError {
    pub(super) tag: Local,
    pub(super) payload: Option<Local>,
}

// Report whether call sites also need payload validation.
pub(super) fn check_runtime_types(c: &Checked) -> Result<bool, String> {
    let payloads = c.has_err_payloads();
    if c.unsupported_callable {
        let issue = if payloads { UNSUPPORTED } else { "open, empty or unresolved callback error sets are not yet supported in codegen/run" };
        return Err(issue.into());
    }
    if !payloads { return Ok(false); }
    let arena = &c.program.arena;
    if c.library_mode || arena.fail_payloads.values().any(|&e| c.ty_of(e) != c.types.u64_) {
        return Err(UNSUPPORTED.into());
    }
    let mut functions = HashMap::new();
    for f in &c.fns {
        if !f.errs.has_payloads() { continue; }
        if f.is_test || f.is_mono { return Err(UNSUPPORTED.into()); }
        functions.insert((f.span.file, f.span.start), &f.errs);
    }
    for set in functions.values().copied().chain(c.err_aliases.values()) {
        if set.iter().any(|tag| set.payload(tag).is_some_and(|t| t != c.types.u64_)) {
            return Err(UNSUPPORTED.into());
        }
    }
    // Resolve each explicit member in its own declaration. A duplicate can share
    // a checked tag, while a removed member or unused generic can have no type.
    let mut declared = false;
    for (mi, module) in c.program.modules.iter().enumerate() {
        for decl in &module.decls {
            let (syntax, resolved) = match decl {
                Decl::Fn(f) => {
                    let Some(set) = &f.err_set else { continue };
                    (set, functions.get(&(f.span.file, f.span.start)).copied())
                }
                Decl::ErrAlias { name, expr, .. } => (expr, c.err_aliases.get(&(mi, name.clone()))),
                _ => continue,
            };
            for &(i, _, _) in &syntax.payloads {
                declared = true;
                if resolved.and_then(|set| set.payload(&syntax.add[i])) != Some(c.types.u64_) {
                    return Err(UNSUPPORTED.into());
                }
            }
        }
    }
    if arena.has_payload_type && !declared { return Err(UNSUPPORTED.into()); }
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
    pub(super) fn new_payload_slot(&mut self) -> Local {
        let slot = self.alloc_slot_ty(self.c.types.u64_);
        self.stack_addr(slot)
    }

    pub(super) fn emit_fail(&mut self, sid: StmtId, tag: &str) {
        let payload = self.c.program.arena.fail_payloads.get(&sid).and_then(|&e| self.lower_scalar_ok(e));
        if self.terminated { return; }
        let tag = self.const_u64(u64::from(hash_err_tag(tag)));
        self.emit_return_err(tag, payload);
    }

    pub(super) fn propagate_error(&mut self, error: CallError) {
        // A partial catch may leave only bare tags in the enclosing function.
        let payload = self.payload_dst.and(error.payload).map(|src| self.load_scalar(src, self.c.types.u64_, false));
        self.emit_return_err(error.tag, payload);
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
