use crate::mir::lower::Lowerer;
use crate::mir::{Inst, Local, MUnOp};
use crate::types::TyId;

impl Lowerer<'_> {
    pub(in crate::mir) fn load_scalar_volatile(&mut self, addr: Local, ty: TyId, mmio: bool) -> Local {
        self.load_scalar_access(addr, ty, self.scalar_bytes(ty), true, mmio)
    }

    pub(super) fn load_scalar_access(
        &mut self, addr: Local, ty: TyId, bytes: u8, volatile: bool, mmio: bool,
    ) -> Local {
        if bytes == 0 { return self.const_u64(0); }
        let d = self.new_local();
        self.emit(Inst::Load { dst: d, addr, bytes, volatile, mmio });
        match (self.c.types.is_signed(ty), bytes) {
            (true, 1) => self.un(MUnOp::Sext8, d),
            (true, 2) => self.un(MUnOp::Sext16, d),
            (true, 4) => self.un(MUnOp::Sext32, d),
            _ => d,
        }
    }

    pub(in crate::mir) fn store_scalar_volatile(&mut self, addr: Local, val: Local, ty: TyId, mmio: bool) {
        self.store_scalar_access(addr, val, ty, true, mmio);
    }

    pub(super) fn store_scalar_access(
        &mut self, addr: Local, val: Local, ty: TyId, volatile: bool, mmio: bool,
    ) {
        let bytes = self.scalar_bytes(ty);
        if bytes != 0 {
            self.emit(Inst::Store { addr, val, bytes, volatile, mmio });
        }
    }
}
