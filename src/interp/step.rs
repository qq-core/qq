//! Execute one MIR instruction and hand calls back to the frame loop.

use super::{MEM_BASE, RODATA_OFF, StepAct, TRAP_EXTERN_CALL, Vm, addr_to_off};
use crate::mir::{Inst, Local, TRAP_DIV0, eval_bin, eval_un};
use std::ops::Range;

fn call_args(regs: &[u64], args: &[Local]) -> Vec<u64> {
    args.iter().map(|a| regs[a.0 as usize]).collect()
}

impl Vm<'_> {
    fn bulk_destination(&mut self, regs: &[u64], dst: Local, len: u64) -> Option<Range<usize>> {
        self.charge(1 + (len >> 6))?;
        let dst = self.slice_range(regs[dst.0 as usize], len)?;
        self.check_write(dst.start, dst.len())?;
        Some(dst)
    }

    pub(super) fn exec_inst(&mut self, inst: &Inst, fp: u64, regs: &mut [u64]) -> Option<StepAct> {
        match inst {
            Inst::Const(d, v) => regs[d.0 as usize] = *v,
            Inst::Copy(d, a) => regs[d.0 as usize] = regs[a.0 as usize],
            Inst::GlobalAddr(d, off) => regs[d.0 as usize] = MEM_BASE + RODATA_OFF + u64::from(*off),
            Inst::GlobalDataAddr(d, off) => regs[d.0 as usize] = self.globals_base + u64::from(*off),
            Inst::StackAddr(d, off) => regs[d.0 as usize] = fp + u64::from(*off),
            Inst::FnAddr(d, fid) => regs[d.0 as usize] = u64::from(fid.0) + 1,
            Inst::Bin { dst, op, a, b } => {
                regs[dst.0 as usize] = self.tr(eval_bin(*op, regs[a.0 as usize], regs[b.0 as usize]), TRAP_DIV0)?;
            }
            Inst::Un { dst, op, a } => regs[dst.0 as usize] = eval_un(*op, regs[a.0 as usize]),
            Inst::Load { mmio: true, .. } | Inst::Store { mmio: true, .. } => return self.trap(0x1f),
            Inst::Load { dst, addr, bytes, .. } => {
                let n = usize::from(*bytes);
                let off = self.tr(addr_to_off(regs[addr.0 as usize], n), 0x20)?;
                self.check_live(off, n)?;
                regs[dst.0 as usize] = match bytes {
                    1 => u64::from(self.mem[off]),
                    2 => u64::from(u16::from_le_bytes([self.mem[off], self.mem[off + 1]])),
                    4 => u64::from(u32::from_le_bytes([
                        self.mem[off], self.mem[off + 1], self.mem[off + 2], self.mem[off + 3],
                    ])),
                    8 => self.read_u64_at(off),
                    _ => return self.trap(0x21),
                };
            }
            Inst::Store { addr, val, bytes, .. } => {
                let n = usize::from(*bytes);
                let off = self.tr(addr_to_off(regs[addr.0 as usize], n), 0x20)?;
                self.check_live(off, n)?;
                self.check_write(off, n)?;
                let v = regs[val.0 as usize];
                match bytes {
                    1 => self.mem[off] = v as u8,
                    2 => self.mem[off..off + 2].copy_from_slice(&(v as u16).to_le_bytes()),
                    4 => self.mem[off..off + 4].copy_from_slice(&(v as u32).to_le_bytes()),
                    8 => self.mem[off..off + 8].copy_from_slice(&v.to_le_bytes()),
                    _ => return self.trap(0x21),
                }
            }
            Inst::MemCopy { dst, src, len } => {
                let n = regs[len.0 as usize];
                let d = self.bulk_destination(regs, *dst, n)?;
                let s = self.slice_range(regs[src.0 as usize], n)?;
                if !s.is_empty() {
                    self.mem.copy_within(s, d.start);
                }
            }
            Inst::MemZero { dst, len } => {
                let n = regs[len.0 as usize];
                let d = self.bulk_destination(regs, *dst, n)?;
                if !d.is_empty() {
                    self.mem[d].fill(0);
                }
            }
            Inst::Call { dst, err, func, args } => {
                let av = call_args(regs, args);
                let fn_idx = func.0 as usize;
                return Some(StepAct::Call {
                    fn_idx, args: av, dst: *dst, err: *err, ret_val: self.prog.fns[fn_idx].returns_val,
                });
            }
            Inst::CallIndirect { dst, callee, sig, args } => {
                let raw = regs[callee.0 as usize];
                if raw == 0 { return self.trap(0x23); }
                let cid = self.tr(usize::try_from(raw - 1).ok(), 0x23)?;
                let Some(cf) = self.prog.fns.get(cid) else { return self.trap(0x23) };
                if cf.fallible || cf.params.len() != args.len() || cf.params.len() != sig.params as usize
                    || cf.returns_val != sig.returns_val || cf.has_sret != sig.has_sret
                    || (sig.has_sret && cf.sret_size != sig.sret_size)
                    || self.prog.addr_taken_fns.binary_search_by_key(&(cid as u32), |f| f.0).is_err()
                {
                    return self.trap(0x23);
                }
                let av = call_args(regs, args);
                return Some(StepAct::Call { fn_idx: cid, args: av, dst: *dst, err: None, ret_val: sig.returns_val });
            }
            Inst::ExternCall { .. } => return self.trap(TRAP_EXTERN_CALL),
            Inst::Runtime { dst, func, args } => {
                let av = call_args(regs, args);
                let rv = self.call_runtime(*func, &av)?;
                if func.returns_val() && let Some(d) = dst {
                    regs[d.0 as usize] = rv;
                }
            }
            Inst::Site { .. } => {}
            Inst::Trap { code } => return self.trap(*code),
        }
        Some(StepAct::Next)
    }
}
