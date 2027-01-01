//! Field precision for the first explicit pointer parameter.
use super::*;

#[path = "field_writes.rs"] pub(super) mod field_writes;

impl Walk<'_> {
    // A descriptor address may be cast back after integer arithmetic.
    // Scalar bindings still discard the payload.
    pub(super) fn cast_payload_type(&self, id: ExprId, inner: ExprId) -> TyId {
        let target = self.c.ty_of(id);
        let source = self.c.ty_of(inner);
        if target == self.c.types.u64_
            && let Ty::Ptr { inner, .. } = *self.c.types.get(source)
            && (self.facts.escape(inner) || self.facts.owns(inner)) { return source; }
        target
    }

    pub(super) fn param0_ident(&self, id: ExprId) -> bool {
        matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(name))
            if self.sig.params.first().is_some_and(|p| p.0 == *name)
                && self.locals.parameter(name))
    }

    // A scalar Vec push can replace all three descriptor fields and their backing.
    // The pointer to the descriptor itself still identifies the same object.
    pub(super) fn receiver_writes(&self, id: ExprId, fid: Option<u32>, fields: u64) -> Option<u64> {
        if !self.param0_ident(id) { return None; }
        let c = self.c;
        let (sid, true) = c.types.struct_id_of(c.ty_of(id))? else { return None };
        let method = c.fns.get(fid? as usize)?;
        if method.recv != Some(sid) { return None; }
        let record = &c.types.structs[sid.0 as usize];
        if method.name == "push" && method.module == record.module && record.fields.len() == 3
            && record.name != "Buf" && let Some((_, _, elem)) = c.vec_buf_elem(c.ty_of(id))
            && is_scalar(c, elem) && method.params.len() == 1 && method.params[0].1 == elem {
            return Some(0b111);
        }
        if fields == 0 || fields >> 31 != 0 { return None; }
        let mut bits = fields;
        while bits != 0 {
            let i = bits.trailing_zeros() as usize;
            let ty = record.fields.get(i)?.ty;
            if ty == c.types.error || matches!(c.types.get(ty), Ty::Ptr { .. }) { return None; }
            if (self.facts.escape(ty) || self.facts.moves(ty)) && !c.vec_buf_elem(ty).is_some_and(|(_, ptr, elem)|
                !ptr && !self.facts.escape(elem) && !self.facts.moves(elem)) {
                return None;
            }
            bits &= bits - 1;
        }
        Some(fields)
    }

    // A direct receiver call can forward bytes selected from the first parameter.
    pub(super) fn param0_strings(&self, id: ExprId, fields: u64) -> bool {
        if fields == 0 || fields >> 31 != 0 || !self.param0_ident(id) { return false; }
        let Some((sid, true)) = self.c.types.struct_id_of(self.c.ty_of(id)) else { return false };
        let record = &self.c.types.structs[sid.0 as usize];
        let mut bits = fields;
        while bits != 0 {
            let i = bits.trailing_zeros() as usize;
            if record.fields.get(i).is_none_or(|f| f.ty != self.c.types.str_) { return false; }
            bits &= bits - 1;
        }
        true
    }

    pub(super) fn mark_param0_mut(&mut self, mut id: ExprId) {
        let c = self.c;
        // A byte buffer may share its storage with strings.
        if !self.facts.const_validation && !self.sum.open_world
            && let Expr::Field { base, .. } = c.program.arena.get_expr(id).0
            && let Some(&ExprRes::FieldAccess(owner, i @ 63..)) = c.expr_res.get(&id)
            && !self.sig.has_trust && !self.sig.has_arena_trust && self.param0_ident(*base)
            && c.types.struct_id_of(c.ty_of(*base)) == Some((owner, true))
            && let Some((sid, false, elem)) = c.vec_buf_elem(c.ty_of(id))
            && elem != c.types.u8_ && is_scalar(c, elem) && c.types.structs[sid.0 as usize].generic_origin.is_some() {
            self.cur.mut_p0_wide_vec = super::super::summary::merged_vector(self.cur.mut_p0_wide_vec, i as u32);
            return;
        }
        let scalar = is_scalar(self.c, self.c.ty_of(id));
        for _ in 0..16 {
            match self.c.program.arena.get_expr(id).0 {
                Expr::Call { callee, .. } => {
                    let Expr::Field { base, .. } = self.c.program.arena.get_expr(*callee).0 else { break };
                    id = *base;
                }
                // Inline arrays and scalar vectors write through their own field.
                Expr::Index { base, .. } if scalar => {
                    let ty = self.c.ty_of(*base);
                    let vector = self.c.vec_buf_elem(ty).is_some_and(|(sid, pointer, elem)| {
                        !pointer && is_scalar(self.c, elem)
                            && self.c.types.structs[sid.0 as usize].generic_origin.is_some()
                    });
                    if !vector && !matches!(self.c.types.get(ty), Ty::Array { .. }) { break; }
                    id = *base;
                }
                _ => break,
            }
        }
        self.cur.mut_p0_fmask |= self.param0_fields(id).unwrap_or(1 << 63);
    }

    // Only the first inline field is needed. Retained stores encode the full path separately.
    pub(super) fn param0_fields(&self, mut id: ExprId) -> Option<u64> {
        for _ in 0..16 {
            match self.c.program.arena.get_expr(id).0 {
                Expr::Field { base, .. } => {
                    let Some(ExprRes::FieldAccess(_, field) | ExprRes::SelfField(_, field)) = self.c.expr_res.get(&id) else { return None };
                    if matches!(self.c.types.get(self.c.ty_of(*base)), Ty::Ptr { .. }) {
                        return (*field < 63 && self.param0_ident(*base)).then(|| 1 << field);
                    }
                    id = *base;
                }
                Expr::AddrOf(base) => id = *base,
                Expr::Cast { inner, .. } if self.c.ty_of(id) == self.c.ty_of(*inner) => id = *inner,
                _ => return None,
            }
        }
        None
    }

    // For a copied record the low and high masks select the first two fields.
    // Bit 31 leaves the entire first field in play until a child is selected.
    pub(super) fn record_pointer_fields(&self, base: ExprId, field: usize, source: u64) -> Option<u64> {
        let c = self.c;
        let Ty::Struct(sid) = *c.types.get(self.sig.params.first()?.1) else { return None };
        let fields = &c.types.structs[sid.0 as usize].fields;
        if fields.len() > 31 || field >= 31 { return None; }
        if self.param0_ident(base) {
            let ty = c.types.unwrap_opts(fields.get(field)?.ty);
            let pending = matches!(c.types.get(ty), Ty::Ptr { .. } | Ty::Struct(_));
            return Some((u64::from(pending) << 31) | (1 << field));
        }
        if source >> 31 == 1 { return Some((source & !(1 << 31)) | (1 << (32 + field))); }
        (source >> 32 != 0).then_some(source)
    }

    pub(super) fn param0_address(&self, id: ExprId) -> u64 {
        let Expr::Field { base, .. } = self.c.program.arena.get_expr(id).0 else { return 1 << 63 };
        if !self.param0_ident(*base) || !matches!(self.c.types.get(self.c.ty_of(*base)), Ty::Ptr { .. }) { return 1 << 63; }
        match self.c.expr_res.get(&id) {
            Some(ExprRes::FieldAccess(_, field)) if *field < 63 => 1 << field,
            _ => 1 << 63,
        }
    }
}
