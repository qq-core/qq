//! Atomic guest memory operations used by the Stage 0 interpreter.

use super::{RuntimeFn, Vm, addr_to_off};

impl Vm<'_> {
    pub(super) fn rt_atomic(&mut self, func: RuntimeFn, ptr: u64, v1: u64, v2: u64) -> Option<u64> {
        let off = self.tr(addr_to_off(ptr, 8), 0x20)?;
        self.check_live(off, 8)?;
        let cur = self.read_u64_at(off);
        let (ret, next) = match func {
            RuntimeFn::AtomicLoad => return Some(cur),
            RuntimeFn::AtomicStore => (0, v1),
            RuntimeFn::AtomicAdd => (cur, cur.wrapping_add(v1)),
            RuntimeFn::AtomicSub => (cur, cur.wrapping_sub(v1)),
            RuntimeFn::AtomicXchg => (cur, v1),
            RuntimeFn::AtomicCas => (cur, if cur == v1 { v2 } else { cur }),
            _ => unreachable!(),
        };
        self.check_write(off, 8)?;
        self.mem[off..off + 8].copy_from_slice(&next.to_le_bytes());
        Some(ret)
    }
}
