//! Record call effects and construct parameter and arena loan masks.
use super::*;
use super::parameter::field_writes::Write;
use super::super::{ir, summary::CaptureWrite};

impl Walk<'_> {
    pub(super) fn param_mask(&mut self, slot: usize) -> Mask {
        Mask { 0: ir::slot_bit(slot), 4: if slot == 1 { 1 << 63 } else { 0 },
            5: self.origins.param(slot), ..EMPTY }
    }

    pub(super) fn mark(&mut self, m: Mask, flags: u16) { self.mark_at(m, flags, None, false); }

    pub(super) fn mark_at(&mut self, m: Mask, flags: u16, expr: Option<ExprId>, store: bool) {
        let write = if store && flags == MUTATE { Write::Store } else { Write::Unknown };
        self.mark_with_write(m, flags, expr, store, write);
    }

    pub(super) fn mark_call_mutation(&mut self, m: Mask, expr: ExprId, call: ExprId, slot: usize) {
        self.mark_with_write(m, MUTATE, Some(expr), false, Write::Call(call, slot as u32));
    }

    fn mark_with_write(&mut self, m: Mask, flags: u16, expr: Option<ExprId>, store: bool, write: Write) {
        if flags & MUTATE != 0 { self.record_field_writes(m, expr, write); }
        let bits = m.0 | m.1;
        let base = self.sig.params.len() + 1;
        if flags & (MUTATE | SCALAR | CLOSE | RESET) != 0 {
            let owned = bits & 1 != 0 && self.sig.recv.and_then(|s| self.c.types.owned_invoke(s)) == Some(self.sig.id);
            if owned || bits >> base.min(63) != 0 {
                self.record_writes(m, flags, expr, store, owned);
            }
        }
        // Keep the loan, returns, exports and other slots intact. Only an interior write is shared.
        let mut writes = m;
        if m.8 && expr.is_some() && matches!(flags, MUTATE | SCALAR) { writes.0 &= !1; }
        self.mark_bits(writes, flags);
    }

    fn record_writes(&mut self, m: Mask, flags: u16, expr: Option<ExprId>, store: bool, owned: bool) {
        // Hidden arguments need the selected path, including implicit pointer loads.
        for (slot, _) in self.origins.slots(m.0, m.1, m.5) {
            if slot as usize <= self.sig.params.len() && !(owned && slot == 0) { continue; }
            let write = CaptureWrite {
                slot, expr: expr.map_or(ir::SC_NO, |e| e.0), flags, store,
            };
            let row = &mut self.sum.capture_writes[self.fid as usize];
            if !row.contains(&write) { row.push(write); }
        }
    }

    pub(super) fn mark_bits(&mut self, m: Mask, flags: u16) {
        let bits = m.0 | m.1;
        if flags & MUTATE != 0 { self.cur.mut_p |= bits; }
        if flags & SCALAR != 0 { self.cur.scalar_mut |= bits; }
        if flags & INVOKE != 0 { self.cur.invoke_p |= bits; }
        if flags & CLOSE != 0 { self.cur.close_p |= bits; }
        if flags & RESET != 0 { self.cur.reset_p |= bits; }
        if flags & GLOBAL != 0 { self.cur.glob_p |= bits; }
        if m.5 != NONE {
            for &(slot, _) in self.origins.get(m.5) { self.sum.slots.record(&mut self.cur, slot, flags); }
        }
    }

    pub(super) fn arena_mask(&mut self, m: Mask) -> Mask {
        Mask { 1: m.0 | m.1, 5: self.origins.arena(m.5), 7: m.7, 10: m.2 | m.10, ..EMPTY }
    }
}
