//! Parameter, global and closure provenance of a returned value.
use super::*;

impl Walk<'_> {
    pub(super) fn returned(&mut self, m: Mask) {
        self.record_return_closures(m.6);
        if m.7 != NONE { self.record_globals(m.7); }
        if m.5 != NONE {
            for &(slot, flags) in self.origins.get(m.5) { self.sum.slots.record(&mut self.cur, slot, flags); }
        }
        self.cur.ret_b |= if self.cur.is_arena { m.0 & !1 } else { m.0 };
        self.cur.ret_a |= m.1 | if self.cur.is_arena { m.0 & 1 } else { 0 };
        if m.0 & 1 != 0 && !self.cur.is_arena {
            self.cur.ret_self_fmask |= if m.2 == 0 { 1 << 63 } else { m.2 };
            self.cur.ret_self_anchor |= m.3;
        }
        if m.0 & 2 != 0 {
            self.cur.ret_p0_fmask |= if m.4 != 0 { m.4 } else { 1 << 63 };
        }
    }

    fn record_return_closures(&mut self, lambdas: Sources) {
        if lambdas == NONE || !matches!(self.c.types.get(self.sig.ret), Ty::Closure { .. }) { return; }
        let fid = self.fid as usize;
        let rows = &mut self.sum.return_closures;
        if fid >= rows.len() { rows.resize_with(fid + 1, Vec::new); }
        for &(eid, _) in self.origins.get(lambdas) {
            let row = &mut rows[fid];
            if !row.contains(&eid) { row.push(eid); }
        }
    }
}
