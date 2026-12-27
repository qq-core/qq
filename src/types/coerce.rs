use super::{Effects, Ty, TyId, TypeArena};

impl Ty {
    // A mismatch is about effects only when the rest of the signature agrees.
    pub(crate) fn callback_effects(&self, target: &Self) -> Option<(Effects, Effects)> {
        let Self::Closure { params: a, ret: ar, errors: ae, effects } = self else { return None };
        let Self::Closure { params: b, ret: br, errors: be, effects: allowed } = target else { return None };
        (a == b && ar == br && ae == be).then_some((*effects, *allowed))
    }
}

impl TypeArena {
    /// A caller's mutable slice slot may target code that only needs the same view for reading.
    pub(crate) fn fn_param_accepts(&self, formal: TyId, slot: TyId) -> bool {
        formal == slot
            || matches!(self.tys.get(formal.0 as usize), Some(Ty::Slice { is_const: true, .. }))
                && matches!(self.tys.get(slot.0 as usize), Some(Ty::Bytes | Ty::Slice { is_const: false, .. }))
                && self.elem_ty(formal) == self.elem_ty(slot)
    }

    pub fn can_widen(&self, from: TyId, to: TyId) -> bool {
        if from == to || from == self.error || to == self.error {
            return true;
        }
        match (self.get(from), self.get(to)) {
            (Ty::Int { bits: a, signed: false }, Ty::Int { bits: b, signed: false }) => a <= b,
            (Ty::Int { bits: a, signed: true }, Ty::Int { bits: b, signed: true }) => a <= b,
            (Ty::Int { bits: a, signed: false }, Ty::Int { bits: b, signed: true }) => a < b,
            (Ty::Float { bits: 32 }, Ty::Float { bits: 64 }) => true,
            (Ty::Ptr { inner: a, .. }, Ty::Ptr { is_const: true, inner: b }) => a == b,
            (Ty::Array { inner, .. }, Ty::Bytes | Ty::Str) if *inner == self.u8_ => true,
            (Ty::Array { inner, .. }, Ty::Slice { inner: s, .. }) => inner == s,
            (Ty::Bytes, Ty::Str) => true,
            (Ty::Slice { inner: a, .. }, Ty::Slice { is_const: true, inner: b }) => a == b,
            (Ty::Slice { inner, is_const }, Ty::Bytes | Ty::Str) => *inner == self.u8_ && (!is_const || to == self.str_),
            (Ty::Bytes | Ty::Str, Ty::Slice { inner, is_const }) => *inner == self.u8_ && (*is_const || from == self.bytes),
            (Ty::FnPtr { params: a, ret: ar, errors: ae }, Ty::FnPtr { params: b, ret: br, errors: be }) => {
                ae == be && ar == br && a.len() == b.len() && a.iter().zip(b).all(|(&p, &s)| self.fn_param_accepts(p, s))
            }
            (a @ Ty::Closure { .. }, b @ Ty::Closure { .. }) => a.callback_effects(b)
                .is_some_and(|(actual, allowed)| (actual.0 & !allowed.0) & Effects::ENFORCED.0 == 0),
            (_, Ty::Opt(inner)) => self.can_widen(from, *inner),
            _ => false,
        }
    }
}
