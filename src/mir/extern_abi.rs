//! Preserve foreign types at the boundary between word-based MIR and C.
use super::{ExternFn, ExternTy};
use crate::check::{Checked, ExprRes};
use crate::types::{FnId, Layout, StructId, Ty, TyId, TypeArena};
use std::collections::{HashMap, HashSet};

#[derive(Debug, Clone)]
pub struct ExternRecord {
    pub name: Option<String>,
    pub fields: Vec<(String, ExternTy, Vec<u64>)>,
    pub packed: bool,
    pub layout: Option<Layout>,
    pub direct_slice: Option<ExternSlice>,
}

impl ExternRecord {
    pub(crate) fn c_tag(name: &str) -> bool {
        name.as_bytes().first().is_some_and(u8::is_ascii_uppercase)
            && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            && !name.starts_with("QQ_")
    }

    fn forward(name: &str) -> Self {
        Self { name: Some(name.into()), fields: Vec::new(), packed: false, layout: None, direct_slice: None }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct ExternSlice {
    pub element: ExternTy,
    pub is_const: bool,
    pub is_str: bool,
}

#[derive(Debug, Clone)]
pub struct ExternPtr {
    pub pointee: ExternTy,
    // Outermost pointer first. Each qualifier applies to its pointee.
    pub qualifiers: Vec<bool>,
}

#[derive(Debug, Clone)]
pub struct ExternSig {
    pub params: Vec<ExternTy>,
    pub ret: ExternTy,
}

#[derive(Debug, Default, Clone)]
pub struct Callbacks {
    pub sigs: Vec<ExternSig>,
    pub by_type: HashMap<TyId, usize>,
    pub by_fn: HashMap<FnId, usize>,
    pub casts: HashMap<Option<FnId>, HashSet<usize>>,
}

impl Callbacks {
    // A raw pointer cast is a no-op in MIR. Its ABI must follow the body
    // when the last call to the function that made the cast disappears.
    pub(super) fn inline(&mut self, caller: FnId, callee: FnId) {
        if let Some(slots) = self.casts.get(&Some(callee)).cloned() {
            self.casts.entry(Some(caller)).or_default().extend(slots);
        }
    }
}

struct CallbackRoot {
    ty: TyId,
    cast: bool,
}

// Walk each extern and each raw cast separately so reachability controls
// the whole signature, including callbacks nested inside records.
fn callbacks(c: &Checked, opaque: &mut Vec<StructId>) -> (Vec<CallbackRoot>, Vec<Vec<TyId>>) {
    let casts = c.callback_casts();
    if c.externs.is_empty() && casts.is_empty() { return (Vec::new(), Vec::new()); }
    let mut seen = vec![usize::MAX; c.types.tys.len()];
    let mut work = Vec::new();
    let mut result = Vec::new();
    let mut roots = vec![Vec::new(); c.externs.len() + casts.len()];
    for (i, root) in roots.iter_mut().enumerate() {
        if let Some(ex) = c.externs.get(i) {
            work.push(ex.ret);
            work.extend(ex.params.iter().map(|p| p.1));
        } else {
            work.push(casts[i - c.externs.len()].1);
        }
        while let Some(ty) = work.pop() {
            let prev = std::mem::replace(&mut seen[ty.0 as usize], i);
            if prev == i { continue; }
            match c.types.get(ty) {
                Ty::FnPtr { params, ret, errors: None } => {
                    if prev == usize::MAX { result.push(CallbackRoot { ty, cast: i >= c.externs.len() }); }
                    root.push(ty);
                    work.push(*ret);
                    work.extend(params);
                }
                Ty::Ptr { inner, .. } | Ty::Array { inner, .. } | Ty::Slice { inner, .. } => work.push(*inner),
                Ty::Struct(id) => {
                    let record = &c.types.structs[id.0 as usize];
                    if record.opaque && prev == usize::MAX { opaque.push(*id); }
                    work.extend(record.fields.iter().map(|f| f.ty));
                }
                _ => {}
            }
        }
    }
    // Prefer declared C types over compatible casts. Each group includes
    // its nested callbacks, whose types are interned before their parents.
    result.sort_unstable_by_key(|root| (root.cast, root.ty.0));
    (result, roots)
}

#[derive(Default)]
struct Records {
    ids: HashMap<TyId, usize>,
    opaque_ids: Vec<StructId>,
    direct_slices: HashMap<TyId, usize>,
    callbacks: Callbacks,
    defs: Vec<ExternRecord>,
}

impl Records {
    fn known(&self, types: &TypeArena, id: TyId) -> Option<ExternTy> {
        use ExternTy::*;
        Some(match *types.get(id) {
            Ty::Void => Void,
            Ty::Bool => Bool,
            Ty::Int { bits, signed } => Int { bits, signed },
            Ty::Float { bits: 32 } => F32,
            Ty::Float { .. } => F64,
            Ty::Enum(_) if types.is_scalar(id) => Int { bits: 32, signed: false },
            Ty::Ptr { is_const, .. } => Ptr { is_const, source: Some(id) },
            Ty::FnPtr { .. } => Callback(self.callbacks.by_type[&id]),
            _ => Record(*self.ids.get(&id)?),
        })
    }

    // Pointer parameters keep their address. Intern the descriptor before its
    // eventual parent so the C emitter sees all children in declaration order.
    fn leaf(&mut self, types: &TypeArena, id: TyId) -> Option<ExternTy> {
        if let Ty::Ptr { mut inner, .. } = *types.get(id) {
            while let Ty::Ptr { inner: next, .. } = *types.get(inner) { inner = next; }
            self.c_slice(types, inner);
        }
        self.known(types, id)
    }

    // Emit children before parents. The checker has excluded by-value cycles.
    // Use an explicit stack so a deep chain need not fit on the host stack.
    fn ty(&mut self, types: &TypeArena, root: TyId) -> Result<ExternTy, String> {
        use ExternTy::*;
        if let Some(ty) = self.leaf(types, root) { return Ok(ty); }
        let mut stack = vec![(root, Vec::new())];
        while let Some((id, mut fields)) = stack.pop() {
            let (name, packed) = match *types.get(id) {
                Ty::Struct(sid) => {
                    let s = &types.structs[sid.0 as usize];
                    if s.opaque { return Err("opaque C record used by value".into()); }
                    if let Some(f) = s.fields.get(fields.len()) {
                        let mut elem = f.ty;
                        let mut dims = Vec::new();
                        while let Ty::Array { inner, len } = *types.get(elem) {
                            dims.push(len);
                            elem = inner;
                        }
                        let field = self.c_slice(types, elem).or_else(|| self.leaf(types, elem));
                        if let Some(ty) = field {
                            fields.push((f.name.clone(), ty, dims));
                            stack.push((id, fields));
                        } else {
                            stack.push((id, fields));
                            stack.push((elem, Vec::new()));
                        }
                        continue;
                    }
                    (Some(s.name.clone()), s.packed)
                }
                Ty::Str | Ty::Bytes | Ty::Slice { .. } => {
                    let is_const = matches!(types.get(id), Ty::Str | Ty::Slice { is_const: true, .. });
                    fields.push(("ptr".into(), Ptr { is_const, source: None }, vec![]));
                    fields.push(("len".into(), Int { bits: 64, signed: false }, vec![]));
                    (None, false)
                }
                _ => return Err("unsupported type in C extern signature".into()),
            };
            let n = self.defs.len();
            self.defs.push(ExternRecord { name, fields, packed, layout: Some(types.layout(id)), direct_slice: None });
            self.ids.insert(id, n);
        }
        Ok(Record(self.ids[&root]))
    }

    // bytes and mutable []byte share a typedef, including through pointers.
    fn slice_key(types: &TypeArena, id: TyId) -> TyId {
        match *types.get(id) {
            Ty::Slice { inner, is_const: false } if inner == types.u8_ => types.bytes,
            _ => id,
        }
    }

    // The C header uses separate slice types for each element and qualifier.
    // Direct calls and record fields use those types.
    fn c_slice(&mut self, types: &TypeArena, id: TyId) -> Option<ExternTy> {
        let (inner, is_const, is_str) = match *types.get(id) {
            Ty::Str => (types.u8_, true, true),
            Ty::Bytes => (types.u8_, false, false),
            Ty::Slice { inner, is_const }
                if matches!(types.get(inner), Ty::Bool | Ty::Int { .. } | Ty::Float { .. } | Ty::Str | Ty::Struct(_)) =>
            {
                (inner, is_const, false)
            }
            _ => return None,
        };
        let key = Self::slice_key(types, id);
        if let Some(&n) = self.direct_slices.get(&key) { return Some(ExternTy::Record(n)); }
        // A record view needs a pointer only. Resolve its tag alongside other
        // pointers after lowering, including views of the enclosing record.
        let element = if matches!(types.get(inner), Ty::Struct(_)) {
            ExternTy::Ptr { is_const, source: Some(id) }
        } else {
            self.c_slice(types, inner).or_else(|| self.known(types, inner)).expect("C slice element")
        };
        let n = self.defs.len();
        self.defs.push(ExternRecord {
            name: None,
            fields: Vec::new(),
            packed: false,
            layout: Some(types.layout(id)),
            direct_slice: Some(ExternSlice { element, is_const, is_str }),
        });
        self.direct_slices.insert(key, n);
        Some(ExternTy::Record(n))
    }

    fn direct_ty(&mut self, types: &TypeArena, id: TyId) -> Result<ExternTy, String> {
        if let Some(ty) = self.c_slice(types, id) { Ok(ty) }
        else { self.ty(types, id) }
    }

    // The full set of by-value records is known only after lowering all signatures.
    fn pointers(&mut self, types: &TypeArena, externs: &[ExternFn]) -> HashMap<TyId, ExternPtr> {
        if externs.is_empty() && self.callbacks.sigs.is_empty() { return HashMap::new(); }
        let signatures = externs.iter().flat_map(|ex| ex.params.iter().chain([&ex.ret]))
            .chain(self.callbacks.sigs.iter().flat_map(|sig| sig.params.iter().chain([&sig.ret])));
        let fields = self.defs.iter().flat_map(|record| record.fields.iter().map(|(_, ty, _)| ty)
            .chain(record.direct_slice.iter().map(|slice| &slice.element)));
        let mut visited = HashSet::new();
        let mut qualifiers = Vec::new();
        let mut incomplete = Vec::new();
        let mut tags = HashMap::new();
        let complete = self.defs.len();
        let mut opaque_record = |name| {
            *tags.entry(name).or_insert_with(|| {
                let index = complete + incomplete.len();
                incomplete.push(ExternRecord::forward(name));
                index
            })
        };
        let mut forward = Vec::new();
        let mut pointers: HashMap<_, _> = signatures.chain(fields).filter_map(|&ty| {
            let ExternTy::Ptr { source: Some(source), .. } = ty else { return None };
            if !visited.insert(source) { return None; }
            let mut id = source;
            qualifiers.clear();
            if let Ty::Slice { is_const, inner } = *types.get(id) {
                qualifiers.push(is_const);
                id = inner;
            }
            while let Ty::Ptr { is_const, inner } = *types.get(id) {
                qualifiers.push(is_const);
                id = inner;
            }
            let pointee = if let Ty::Struct(sid) = *types.get(id) {
                let s = &types.structs[sid.0 as usize];
                let record = if s.opaque {
                    opaque_record(s.name.as_str())
                } else if let Some(&record) = self.ids.get(&id) {
                    record
                } else {
                    if ExternRecord::c_tag(&s.name) {
                        forward.push((source, id, s.name.as_str(), std::mem::take(&mut qualifiers)));
                    }
                    return None;
                };
                ExternTy::Record(record)
            } else if let Some(&record) = self.direct_slices.get(&Self::slice_key(types, id)) {
                ExternTy::Record(record)
            } else {
                use ExternTy::*;
                match self.known(types, id)? {
                    Void if qualifiers.len() > 1 => Void,
                    ty @ (Bool | Int { .. } | F32 | F64 | Callback(_)) => ty,
                    _ => return None,
                }
            };
            Some((source, ExternPtr { pointee, qualifiers: std::mem::take(&mut qualifiers) }))
        }).collect();
        // A pointer-only parent may hide an opaque field from ABI lowering.
        // Reserve that tag without emitting a declaration for the unused field.
        for &id in &self.opaque_ids { opaque_record(types.structs[id.0 as usize].name.as_str()); }
        if !forward.is_empty() {
            // Value records and opaque declarations already own their C tags.
            let mut names: HashMap<_, _> = self.defs.iter()
                .filter_map(|r| r.name.as_deref().map(|name| (name, None)))
                .collect();
            names.extend(tags.into_keys().map(|name| (name, None)));
            // A mixed callback slot still names a record even though its
            // private slice type omits the pointee. Count it in tag conflicts.
            let private = self.ids.keys().filter_map(|&id| {
                let Ty::Slice { inner, .. } = *types.get(id) else { return None };
                let Ty::Struct(sid) = *types.get(inner) else { return None };
                Some((inner, types.structs[sid.0 as usize].name.as_str()))
            });
            for (id, name) in forward.iter().map(|&(_, id, name, _)| (id, name)).chain(private) {
                let slot = names.entry(name).or_insert(Some(id));
                if *slot != Some(id) { *slot = None; }
            }
            let mut records = HashMap::new();
            for (source, id, name, qualifiers) in forward {
                if names.get(name) != Some(&Some(id)) { continue; }
                let record = *records.entry(id).or_insert_with(|| {
                    let index = self.defs.len() + incomplete.len();
                    incomplete.push(ExternRecord::forward(name));
                    index
                });
                pointers.insert(source, ExternPtr { pointee: ExternTy::Record(record), qualifiers });
            }
        }
        self.defs.extend(incomplete);
        pointers
    }
}

// Mutable and const slice parameters can share one callback slot. Preserve
// the exact nominal types of other parameters and of the result.
fn callback_key(types: &TypeArena, params: &[TyId], ret: TyId) -> (TyId, Vec<(TyId, bool)>) {
    let params = params.iter().map(|&p| match types.get(p) {
        Ty::Bytes => (types.u8_, true),
        Ty::Slice { inner, .. } => (*inner, true),
        _ => (p, false),
    }).collect();
    (ret, params)
}

impl Records {
    fn collect_callbacks(&mut self, c: &Checked, ids: Vec<CallbackRoot>) -> Result<(), String> {
        let types = &c.types;
        let mut slots = HashMap::new();
        let mut exposed = Vec::new();
        let mut mixed = HashSet::new();
        for CallbackRoot { ty: id, cast } in ids {
            let Ty::FnPtr { params, ret, errors: None } = types.get(id) else { unreachable!() };
            let next = exposed.len();
            let slot = *slots.entry(callback_key(types, params, *ret)).or_insert(next);
            if slot == next {
                exposed.push((params, *ret, cast));
            } else if exposed[slot].2 == cast {
                for (i, (p, first)) in params.iter().zip(exposed[slot].0.iter()).enumerate() {
                    if Self::slice_key(types, *p) != Self::slice_key(types, *first) { mixed.insert((slot, i)); }
                }
            }
        }
        if exposed.is_empty() { return Ok(()); }
        for (i, ty) in types.tys.iter().enumerate() {
            if let Ty::FnPtr { params, ret, errors: None } = ty
                && let Some(&n) = slots.get(&callback_key(types, params, *ret))
            {
                self.callbacks.by_type.insert(TyId(i as u32), n);
            }
        }
        for (slot, (params, ret, _)) in exposed.into_iter().enumerate() {
            let params = params.iter().enumerate()
                // One function address serves all compatible slots. Only conflicting
                // parameter qualifiers need the common internal representation.
                .map(|(i, &p)| if mixed.contains(&(slot, i)) { self.ty(types, p) } else { self.direct_ty(types, p) })
                .collect::<Result<_, _>>()?;
            let ret = self.direct_ty(types, ret)?;
            self.callbacks.sigs.push(ExternSig { params, ret });
        }
        for (&id, res) in &c.expr_res {
            if let ExprRes::FnVal(f) = *res && let Some(&n) = self.callbacks.by_type.get(&c.ty_of(id)) {
                self.callbacks.by_fn.insert(f, n);
            }
        }
        Ok(())
    }
}

pub(super) struct Lowered {
    pub externs: Vec<ExternFn>,
    pub extern_records: Vec<ExternRecord>,
    pub extern_ptrs: HashMap<TyId, ExternPtr>,
    pub callbacks: Callbacks,
}

pub(super) fn lower(c: &Checked) -> Result<Lowered, String> {
    let mut records = Records::default();
    let (ids, roots) = callbacks(c, &mut records.opaque_ids);
    records.collect_callbacks(c, ids)?;
    let mut externs = Vec::with_capacity(c.externs.len());
    let mut roots = roots.into_iter();
    for (ex, callbacks) in c.externs.iter().zip(&mut roots) {
        externs.push(ExternFn {
            id: ex.id,
            callbacks: callbacks.into_iter().map(|id| records.callbacks.by_type[&id]).collect(),
            link_name: ex.link_name.clone(),
            params: ex.params.iter().map(|p| records.direct_ty(&c.types, p.1)).collect::<Result<_, _>>()?,
            ret: records.direct_ty(&c.types, ex.ret)?,
        });
    }
    for (&(owner, _), callbacks) in c.callback_casts().iter().zip(roots) {
        let slots = records.callbacks.casts.entry(owner).or_default();
        slots.extend(callbacks.iter().map(|ty| records.callbacks.by_type[ty]));
    }
    Ok(Lowered {
        extern_ptrs: records.pointers(&c.types, &externs),
        externs,
        extern_records: records.defs,
        callbacks: records.callbacks,
    })
}
