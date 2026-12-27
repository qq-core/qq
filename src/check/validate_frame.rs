//! Frame storage for explicit locals and scoped cleanups.
use super::{collect::Checker, fx::{FxSet, NO_TY}, *};

pub(super) enum FrameSource<'a> { Ordinary, Cutover(&'a [TyId]) }

#[derive(Default)]
pub(super) struct ScopedFrame {
    pub producers: FxSet<ExprId>,
    pub slots: Vec<TyId>,
}

impl ScopedFrame {
    pub(super) fn note(&mut self, owner: ExprId, left: Option<ExprId>, types: &[TyId]) {
        if !self.producers.remove(&owner) { return; }
        self.slots.push(types[owner.0 as usize]);
        if let Some(id) = left { self.slots.push(types[id.0 as usize]); }
    }
}

impl Checker<'_> {
    pub(super) fn validate_frame(&mut self, fid: FnId, locals: u64, source: FrameSource<'_>) {
        let slots = match source {
            FrameSource::Ordinary => self.drops.implicit.frame_slots.get(&fid).map_or(&[][..], Vec::as_slice),
            FrameSource::Cutover(slots) => slots,
        };
        let total = slots.iter().filter(|&&ty| ty != NO_TY && ty != self.types.error)
            .fold(locals, |size, &ty| size.saturating_add(self.types.layout(ty).size));
        if total > MAX_TYPE_BYTES {
            let f = &self.fns[fid.0 as usize];
            self.diags.error("E117", f.span, format!("function '{}' local stack size exceeds 1 GiB", f.display_name(&self.types)));
        }
    }
}
