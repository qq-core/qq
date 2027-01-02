mod agg_eq;
mod builtin;
mod call;
mod callback_input;
mod mono_te;
mod capture;
mod closure;
mod collect;
mod compat;
mod consts;
mod defaults;
mod destruction;
mod drop_borrow;
mod drop_fresh;
mod drop_projection;
mod eff_blame;
mod effects;
mod borrowed_call;
mod erased;
mod erased_lower;
mod err_payload;
mod err_alias;
mod expr;
mod ffi;
mod fstr;
mod fx;
mod imports;
mod reexport;
pub(crate) mod implicit;
mod infer;
mod iter_desugar;
mod iter_view;
mod lambda;
mod layout;
mod locals;
mod mono;
mod opaque;
mod mono_name;
mod numeric;
mod owned;
mod owned_safety;
mod patterns;
mod reach;
mod reflect;
mod reflect_exp;
mod reserve;
mod sdk_transfer;
mod safety;
mod safety_alias;
mod safety_arena;
mod safety_borrow;
mod safety_cache;
mod safety_defer;
mod safety_expr;
mod safety_field;
mod safety_must;
mod safety_path;
mod safety_pointer;
mod view_coerce;
mod safety_stack;
mod safety_state;
mod safety_sum;
mod safety_util;
mod sigs;
mod stmt;
mod suggest;
mod validate;
mod validate_const;
mod validate_const_value;
mod validate_expr;
mod validate_facts;
mod validate_frame;
mod zero_value;
pub(crate) mod scfg;

use crate::ast::*;
use crate::mir::RuntimeFn;
use crate::span::{DiagBag, SourceMap, Span};
use crate::types::*;
use std::collections::HashMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Builtin {
    Assert,
    Trap,
    ComptimeError,
    Load,
    Store,
    VolatileLoad,
    VolatileStore,
    MemZero,
    MemCopy,
    AlignUp,
    SizeOf,
    AlignOf,
    Arg,      // arg(i) str  (combines ArgPtr + ArgLen)
    Getenv,   // getenv(name str) ?str
    ReadDir,  // sys_read_dir(path str) ?str
    RealPath, // sys_realpath(path str) ?str
    AsmU32(u32),
    DropVal(Option<FnId>),
    Cast(TyId),
    Rt(RuntimeFn),
}

impl Builtin {
    fn is_load(self) -> bool { matches!(self, Self::Load | Self::VolatileLoad) }
    fn is_store(self) -> bool { matches!(self, Self::Store | Self::VolatileStore) }
    pub(crate) fn is_mmio(self) -> bool { matches!(self, Self::VolatileLoad | Self::VolatileStore) }
    fn is_mem(self) -> bool {
        self.is_load() || self.is_store() || matches!(self, Self::MemZero | Self::MemCopy)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FStrMode { Owned, ArgGuard, ViewHeap, ViewStack }

#[derive(Debug, Clone)]
pub enum ExprRes {
    Local(String),
    Global(GlobalId),
    SelfField(StructId, usize),
    WithField(String, StructId, usize),
    Const(u64),
    FloatConst(f64),
    ConstStr(u32),
    ConstArray(u32),
    EnumVal(EnumId, u32),
    EnumConstruct(EnumId, u32),
    Fn(FnId),
    FnVal(FnId),
    ExternFn(ExternId),
    MethodCall { recv: ExprId, func: FnId },
    IfaceCall { recv: ExprId, iface: IfaceId, method: usize },
    Builtin(Builtin),
    TypeSize(u64),
    TypeAlign(u64),
    FieldAccess(StructId, usize),
    SliceLen,
    SlicePtr,
    None,
    OptTry,
    FStr { buf_new: FnId, parts: Vec<FnId>, close_fn: Option<FnId>, mode: FStrMode },
    PushFStr {
        recv: Option<ExprId>,
        push_fn: FnId,
        buf_sid: StructId,
        buf_new: FnId,
        push_buf: FnId,
        close_fn: FnId,
        parts: Vec<FnId>,
        need_alias_check: bool,
    },
    Closure { thunk: FnId, captures: Vec<(String, Option<usize>, bool)> },
    Capture(usize, bool),
}

#[derive(Debug, Clone)]
pub struct ConstArrayInfo {
    pub module: usize,
    pub name: String,
    pub ty: TyId,
    pub align: u32,
    pub bytes: Vec<u8>,
    pub is_private: bool,
}

#[derive(Debug, Clone)]
pub struct GlobalInfo {
    pub id: GlobalId,
    pub module: usize,
    pub name: String,
    pub ty: TyId,
    pub offset: u32,
    pub init: Option<ExprId>,
    pub is_private: bool,
    pub doc: String,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub struct ExternInfo {
    pub id: ExternId,
    pub module: usize,
    pub name: String,
    pub link_name: String,
    pub params: Vec<(String, TyId)>,
    pub ret: TyId,
    pub effects: Effects,
    pub reqs: Vec<ExprId>,
    pub ens: Vec<ExprId>,
    pub is_private: bool,
    pub doc: String,
    pub span: Span,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct CheckOpts {
    pub warn_leaks: bool,
    pub freestanding: bool,
    pub stack_limit: Option<u64>,
    pub safety_cfg_cutover: bool,
    pub library_mode: bool,
}

#[derive(Debug, Clone)]
pub struct FnSig {
    pub id: FnId,
    pub intrinsic: Option<Intrinsic>,
    pub module: usize,
    pub recv: Option<StructId>,
    pub recv_enum: Option<EnumId>,
    pub name: String,
    pub params: Vec<(String, TyId, bool)>,
    pub defaults: Vec<Option<ExprId>>,
    pub ret: TyId,
    pub ret_inferred: bool,
    pub fallible: bool,
    pub errs_explicit: Option<ErrSet>,
    pub errs: ErrSet,
    pub declared_effects: Effects,
    pub inferred_effects: Effects,
    pub is_test: bool,
    pub is_private: bool,
    pub is_mono: bool,
    pub has_trust: bool,
    pub has_arena_trust: bool,
    pub trust_blocks: u32,
    pub sole_write: bool,
    pub doc: String,
    pub span: Span,
}

impl collect::Checker<'_> {
    fn check_intrinsic(&mut self, sig: &mut FnSig, decl: &FnDecl, tag: Intrinsic) {
        let t = &self.types;
        let unary = |arg, ret| sig.ret == ret && matches!(sig.params.as_slice(), [(_, p, false)] if *p == arg);
        let (valid, expected) = match tag {
            Intrinsic::TestThread => (false, "unknown intrinsic"),
            Intrinsic::Crc32Ieee => (
                sig.ret == t.u64_ && matches!(sig.params.as_slice(), [(_, c, false), (_, s, false)] if *c == t.u64_ && *s == t.str_),
                "'@intrinsic(crc32_ieee)' requires '(uint, str) uint'",
            ),
            Intrinsic::Utf8Valid => (unary(t.str_, t.bool_), "'@intrinsic(utf8_valid)' requires '(str) bool'"),
            Intrinsic::Bits64 => (unary(t.f64_, t.u64_) || unary(t.u64_, t.f64_), "'@intrinsic(bits64)' requires '(f64) uint' or '(uint) f64'"),
            Intrinsic::F32Abs | Intrinsic::F32Sqrt => (unary(t.f32_, t.f32_), "expected '(f32) f32' for this intrinsic"),
            Intrinsic::F64Abs | Intrinsic::F64Sqrt | Intrinsic::F64Trunc | Intrinsic::F64Floor | Intrinsic::F64Ceil | Intrinsic::F64Round =>
                (unary(t.f64_, t.f64_), "expected '(f64) f64' for this intrinsic"),
        };
        if !self.modules[sig.module].is_std {
            self.diags.error("E012", decl.span, "'@intrinsic' is reserved for standard library functions");
        } else if sig.fallible || !sig.defaults.is_empty() || !decl.reqs.is_empty() || !decl.ens.is_empty() || !decl.effects.is_empty() {
            self.diags.error("E012", decl.span, "'@intrinsic' functions cannot have errors, defaults, contracts or effects");
        } else if !valid {
            self.diags.error("E012", decl.span, expected);
        } else {
            sig.intrinsic = Some(tag);
        }
    }
}

impl FnSig {
    pub(crate) fn main_id(fns: &[Self]) -> Option<FnId> {
        fns.iter().filter(|f| f.is_main()).min_by_key(|f| f.module != 0).map(|f| f.id)
    }

    pub(crate) fn is_main(&self) -> bool {
        !self.is_test && self.name == "main" && self.recv.is_none() && self.recv_enum.is_none()
    }

    // Only the last _ is directly addressable. Earlier use parameters still supply fields.
    fn param_binding(params: &[Param], i: usize) -> String {
        let p = &params[i];
        if p.use_fields && p.name == "_" && params[i + 1..].iter().any(|next| next.name == "_") {
            format!("$use${i}")
        } else { p.name.clone() }
    }

    fn param_name(binding: &str) -> &str {
        if binding.starts_with("$use$") { "_" } else { binding }
    }

    fn param_index(&self, name: &str) -> Option<usize> {
        self.params.iter().position(|p| Self::param_name(&p.0) == name)
    }

    #[inline]
    pub fn default_of(&self, i: usize) -> Option<ExprId> {
        self.defaults.get(i).copied().flatten()
    }

    pub fn display_name(&self, types: &TypeArena) -> String {
        if self.is_test {
            return format!("test \"{}\"", self.name);
        }
        if let Some(sid) = self.recv {
            if types.owned_invoke(sid).is_some() { return "closure".into(); }
            return format!("{}.{}", types.structs[sid.0 as usize].name, self.name);
        }
        if let Some(eid) = self.recv_enum { return format!("{}.{}", types.enums[eid.0 as usize].name, self.name); }
        self.name.clone()
    }

    pub fn effective_effects(&self) -> Effects {
        if self.is_private {
            self.inferred_effects
        } else {
            self.declared_effects.union(self.inferred_effects)
        }
    }

    fn has_const_slice_of(&self, types: &TypeArena, elem: TyId) -> bool {
        self.params.iter().any(|(_, ty, _)| {
            matches!(types.get(*ty), Ty::Slice { is_const: true, inner } if *inner == elem)
        })
    }

    pub(crate) fn with_param_index(&self, name: &str, record: StructId, types: &TypeArena) -> Option<usize> {
        self.params.iter().rposition(|(param, ty, fields)| {
            *fields && param == name && types.source_record(*ty).is_some_and(|(id, _)| id == record)
        })
    }
}

pub(crate) fn with_binding_key(record: StructId, stmt: StmtId) -> String {
    // Source identifiers cannot spell an explicit with binding's key.
    format!("$with${}${}", record.0, stmt.0)
}

pub type FnBody = (FnId, usize, Vec<ExprId>, Vec<ExprId>, Vec<StmtId>);

pub struct Checked {
    pub(crate) library_mode: bool,
    pub(crate) unsupported_callable: bool,
    // Borrowed formatting arguments of scalar calls, with their transitive retention effect.
    format_views: fx::FxMap<ExprId, bool>,
    pub program: Program,
    pub types: TypeArena,
    pub fns: Vec<FnSig>,
    pub fn_bodies: Vec<FnBody>,
    pub globals: Vec<GlobalInfo>,
    pub globals_size: u32,
    pub externs: Vec<ExternInfo>,
    pub consts: HashMap<(usize, String), (TyId, u64, bool)>, // (ty, raw_u64_or_f64_bits, is_private)
    pub const_strs: Vec<Vec<u8>>,
    pub const_arrays: Vec<ConstArrayInfo>,
    pub err_aliases: HashMap<(usize, String), ErrSet>,
    pub mod_names: HashMap<String, usize>,
    /// Per-module import alias table: `(module_idx, alias) -> target_module_idx`.
    exports: reexport::Exports,
    pub mod_aliases: HashMap<(usize, String), usize>,
    pub(crate) trusted_mem: fx::FxMap<usize, Span>,
    pub expr_ty: HashMap<ExprId, TyId>,
    readonly_places: fx::FxSet<ExprId>,
    pub expr_err: HashMap<ExprId, ErrSet>,
    pub expr_res: HashMap<ExprId, ExprRes>,
    fn_values: locals::FnValues,
    forwarded_params: fx::FxMap<FnId, Vec<usize>>,
    erased_bounds: Vec<erased::Bound>,
    pub call_arg_order: HashMap<ExprId, Vec<usize>>,
    /// Per-statement resolved variable type (for `DeclVar`, `ForRange`, `ForIter`, `If`, `While`, `UseBind`).
    pub stmt_var_ty: HashMap<StmtId, TyId>,
    pub(crate) drops: destruction::Destructors,
    pub(crate) thread_substs: fx::FxMap<FnId, fx::FxMap<String, TyId>>,
    pub stmt_close: HashMap<StmtId, FnId>,
    /// Resolved `With` statement unique local key and struct ID.
    pub stmt_with_key: HashMap<StmtId, (String, StructId)>,
    /// Deterministic vtable list: `(iface_id, struct_id, method_fn_ids)` (populated in `init_fn`).
    pub vtables: Vec<(IfaceId, StructId, Vec<FnId>)>,
    /// Expressions coerced/cast from `*S` to an `iface` fat value -> index into `vtables`.
    pub expr_iface_box: HashMap<ExprId, u32>,
    /// Docs map keyed by `(module_idx, decl_name)`.
    pub docs: HashMap<(usize, String), String>,
    pub(crate) erased_generated: fx::FxSet<FnId>,
    pub(crate) legacy_safety_runs: u32,
}

impl Checked {
    pub fn ty_of(&self, id: ExprId) -> TyId {
        self.expr_ty.get(&id).copied().unwrap_or(self.types.error)
    }

    pub fn lookup_module(&self, from_mod: usize, name: &str) -> Option<usize> {
        self.mod_aliases
            .get(&(from_mod, name.to_string()))
            .or_else(|| self.mod_names.get(name))
            .copied()
    }

    pub fn vec_buf_elem(&self, id: TyId) -> Option<(StructId, bool, TyId)> {
        vec_buf_elem_with(&self.types, id, |mi| &self.program.modules[mi].name, |mi| self.program.modules[mi].is_std)
    }

    pub fn is_str_buf_ty(&self, id: TyId) -> bool {
        self.vec_buf_elem(id).is_some_and(|(sid, _, elem)| {
            let si = &self.types.structs[sid.0 as usize];
            elem == self.types.u8_ && si.name == "Buf" && self.program.modules[si.module].is_std
        })
    }

    pub fn is_byte_cmp_ty(&self, id: TyId) -> bool {
        (self.types.is_slice_like(id) && self.types.elem_ty(id) == Some(self.types.u8_)) || self.is_str_buf_ty(id)
    }

    pub fn lookup_imported_const(&self, from_mod: usize, name: &str) -> Option<u64> {
        self.lookup_imported_const_entry(from_mod, name).map(|(_, v)| v)
    }

    pub fn lookup_imported_const_entry(&self, from_mod: usize, name: &str) -> Option<(TyId, u64)> {
        if name.starts_with('_') { return None; }
        let mut sel = None;
        for imp in &self.program.modules[from_mod].imports {
            let ImportItems::List(items) = &imp.items else { continue };
            if !items.iter().any(|(n, _)| n == name) { continue; }
            let Some(tmi) = imp.target else { continue };
            let tmi = self.exports.owner(tmi, name);
            if self.program.modules[tmi].hides(&self.program.modules[from_mod], name) { continue; }
            if let Some(&(ct, v, _)) = self.consts.get(&(tmi, name.to_string())) {
                if sel.is_some_and(|(pm, _, _)| pm != tmi) { return None; }
                sel = Some((tmi, ct, v));
            }
        }
        if let Some((_, ct, v)) = sel { return Some((ct, v)); }
        let mut glob = None;
        for imp in &self.program.modules[from_mod].imports {
            if imp.items != ImportItems::All { continue; }
            let Some(tmi) = imp.target else { continue };
            let tmi = self.exports.owner(tmi, name);
            if tmi == from_mod { continue; }
            if self.program.modules[tmi].hides(&self.program.modules[from_mod], name) { continue; }
            if let Some(&(ct, v, _)) = self.consts.get(&(tmi, name.to_string())) {
                if glob.is_some_and(|(pm, _, _)| pm != tmi) { return None; }
                glob = Some((tmi, ct, v));
            }
        }
        glob.map(|(_, ct, v)| (ct, v))
    }
}

pub fn vec_buf_elem_with<'a>(
    types: &TypeArena,
    id: TyId,
    mod_name: impl FnOnce(usize) -> &'a str,
    is_std: impl FnOnce(usize) -> bool,
) -> Option<(StructId, bool, TyId)> {
    let (sid, is_ptr) = types.struct_id_of(id)?;
    let elem = vec_buf_record(types, sid, mod_name, is_std)?;
    Some((sid, is_ptr, elem))
}

fn vec_buf_record<'a>(
    types: &TypeArena,
    sid: StructId,
    mod_name: impl FnOnce(usize) -> &'a str,
    is_std: impl FnOnce(usize) -> bool,
) -> Option<TyId> {
    let si = &types.structs[sid.0 as usize];
    if si.fields.len() < 2 || si.fields[0].name != "ptr" || si.fields[1].name != "len" || !is_std(si.module) {
        return None;
    }
    let mn = mod_name(si.module);
    if matches!(mn, "vec" | "std_vec" | "std/vec")
        && let Some((_, orig, args)) = &si.generic_origin
        && orig == "Vec"
        && args.len() == 1
    {
        return Some(args[0]);
    }
    if matches!(mn, "str" | "std_str" | "std/str") && si.name == "Buf" {
        return Some(types.u8_);
    }
    None
}

pub fn check_with_opts(program: Program, sm: &SourceMap, diags: &mut DiagBag, opts: CheckOpts) -> Checked {
    let c = collect::check_with_opts(program, sm, diags, opts);
    safety_expr::call_view::finish(c, sm, diags, opts.safety_cfg_cutover)
}

pub fn check(program: Program, sm: &SourceMap, diags: &mut DiagBag) -> Checked {
    check_with_opts(program, sm, diags, CheckOpts::default())
}
pub(crate) use reflect::is_any_type_prop;
pub use sigs::SigsOpts;
