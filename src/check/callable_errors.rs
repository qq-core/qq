use super::{collect::Checker, *};

pub(super) const TYPE_NODE_LIMIT: u32 = 512;

impl Checker<'_> {
    pub(super) fn callable_contract_fits(&self, sig: TyId, errors: &CallableErrors, depth: u32, budget: &mut u32) -> bool {
        self.ty_mono_ok(sig, depth, budget) && match errors {
            CallableErrors::Open => true,
            CallableErrors::Closed(set) => set.iter().all(|tag| {
                self.ty_mono_ok(set.payload(tag).unwrap_or(self.types.void), depth, budget)
            }),
        }
    }
}
