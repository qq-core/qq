use crate::check as ck;
use super::{Checker, ExprId, SCtx, State};
use crate::ast::{Decl, Module};
use super::effects::cleanup_note;

fn replacement_hint(
    arg: &str, rhs: Option<&ck::ExprRes>, swap: bool, view: bool, bound: impl Fn(&str) -> bool,
) -> String {
    let reason = "cannot drop the old value automatically";
    let value = match rhs {
        Some(ck::ExprRes::Local(name)) => name.as_str(),
        _ => "",
    };
    let taken = |name: &str| value == name || arg.strip_prefix('&') == Some(name) || bound(name);
    let (alias, module) = if !taken("mem") { ("", "mem") } else if !taken("slots") { (" as slots", "slots") } else {
        if swap {
            return format!("{reason} (use 'std/mem' with a free alias to swap distinct initialized slots)");
        }
        return format!("{reason} (for an initialized slot, import 'std/mem' with a free alias \
            and discard the result of 'replace')");
    };
    if value.is_empty() {
        if view {
            return format!("{reason} (have the caller initialize a distinct slot of the same type \
                with the right-hand side. Use 'import std/mem{alias}' and '{module}.swap' with '{arg}' \
                and a pointer to that slot. Return the old value there)");
        }
        if swap {
            return format!("{reason} (initialize a distinct slot of the same type with the right-hand side, \
                then use 'import std/mem{alias}' and '{module}.swap' with '{arg}' and the address of that slot. \
                Handle the old value there)");
        }
        return format!("{reason} (if initialized, save the original right-hand side in a local of the slot type. \
            Use 'import std/mem{alias}' and discard the result of '{module}.replace' with \
            '{arg}' and the saved value)");
    }
    if view {
        return format!("{reason} (have the caller initialize a distinct slot of the same type with the new value. \
            Take '{value}' as a mutable pointer to that slot and use 'import std/mem{alias}' with \
            '{module}.swap({arg}, {value})'. '{value}' receives the old value)");
    }
    if swap {
        return format!("{reason} (for distinct initialized slots, use 'import std/mem{alias}' and \
            '{module}.swap({arg}, &{value})'. Handle the old value in '{value}' or return it to the caller)");
    }
    format!("{reason} (if initialized, drop it with 'import std/mem{alias}' and \
        '_ = {module}.replace({arg}, {value})')")
}

// Replacing a value that can contain a view may tie the return value to
// the updated slot. Swapping keeps both owners in initialized storage.
fn returns_view(types: &ck::TypeArena, modules: &[Module], ty: ck::TyId) -> bool {
    use crate::check::safety_util::{can_store_escape, is_send_ty};
    can_store_escape(types, modules, ty, &mut Vec::new()) && !is_send_ty(types, modules, ty, &mut Vec::new())
}

// Direct parameters and unpacked fields can name a slot without introducing
// an extra borrow or requiring an unaligned pointer.
fn direct_slot<'a, T>(
    arena: &crate::ast::Arena, types: &ck::TypeArena, id: ExprId, res: Option<&ck::ExprRes>,
    receiver: Option<T>, resolve: impl FnOnce(ExprId) -> Option<(T, &'a str)>,
) -> Option<(T, String)> {
    use ck::{Expr, ExprRes};
    match (&arena.exprs.get(id.0 as usize)?.0, res) {
        (Expr::Deref(p), _) => resolve(*p).map(|(v, name)| (v, name.to_owned())),
        (Expr::Field { base, name }, Some(ExprRes::FieldAccess(s, _))) if !types.structs[s.0 as usize].packed =>
            resolve(*base).map(|(v, root)| (v, format!("&{root}.{name}"))),
        (Expr::Ident(name), Some(ExprRes::SelfField(s, _))) if !types.structs[s.0 as usize].packed =>
            Some((receiver?, format!("&{name}"))),
        _ => None,
    }
}

impl Checker<'_> {
    // Use the spelling of a direct parameter or field in the replacement hint.
    // Taking the address of a packed field can itself require a new effect.
    pub(in crate::check) fn replacement_error(
        &self, arena: &crate::ast::Arena, sid: ck::StmtId, id: ExprId, sc: &SCtx, st: &State,
    ) -> String {
        let place = direct_slot(arena, &self.types, id, self.expr_res.get(&id), sc.self_vid, |base| {
            let v = self.parameter_root(base, sc, st)?;
            Some((v, sc.name_of(v)))
        });
        let reason = "cannot drop the old value automatically";
        let target = self.extract_var_path(arena, id, sc)
            .or_else(|| place.as_ref().map(|&(v, _)| (v, String::new())));
        if let Some((v, path)) = target {
            if st.is_path_deferred(v, &path) {
                return format!("{reason} (cleanup is deferred, mutate in place)");
            }
            if st.is_path_closed(v, &path) {
                return format!("{reason} (make cleanup consistent on every path before assigning)");
            }
        }
        let fallback = || format!("{reason} (mutate in place or assign directly to the owner)");
        let ck::Stmt::Assign { value, .. } = *arena.get_stmt(sid).0 else { return fallback() };
        let Some((_, rhs)) = arena.exprs.get(value.0 as usize) else { return fallback() };
        let site = arena.get_stmt(sid).1;
        let compound = !matches!(arena.get_expr(value).0, ck::Expr::Ident(_));
        if self.diags.items.iter().any(|d| d.span == *rhs || d.span == site
            || (compound && d.span.file == site.file && d.span.start >= site.start)) { return fallback(); }
        let note = |ty| cleanup_note(ty, &self.types, self.mod_meta(), &self.fns, &self.drops,
            |t| self.known_close_fn(t));
        if let Some((_, arg)) = place {
            let ty = self.expr_ty[id.0 as usize];
            let view = returns_view(&self.types, self.mod_meta(), ty);
            let cleanup = if view { None } else { note(ty) };
            let rhs = self.expr_res.get(&value).filter(|_| self.expr_ty[value.0 as usize] == ty);
            let hint = replacement_hint(&arg, rhs, cleanup.is_none(), view, |name| {
                sc.vid_name.iter().any(|local| local == name)
                    || sc.auto.caller.is_some_and(|id| {
                        let sig = &self.fns[id.0 as usize];
                        occupied(&self.types, sig, self.modules, &self.exports, name)
                    })
                    || (!sc.with_roots.is_empty() && self.stmt_with_key.values().any(|(key, s)| {
                        sc.with_roots.contains_key(key) && self.types.structs[s.0 as usize].field_index(name).is_some()
                    }))
            });
            return hint + cleanup.as_deref().unwrap_or_default();
        }
        vector_hint(arena, (&self.types, &self.readonly_places), (id, value), |e| self.expr_res.get(&e),
            |e| self.expr_ty[e.0 as usize], |t| self.vec_buf_elem(t).map(|(_, _, ty)| ty), note)
            .unwrap_or_else(fallback)
    }
}

fn occupied(
    types: &ck::TypeArena, sig: &ck::FnSig, modules: &[Module],
    exports: &crate::check::reexport::Exports, name: &str,
) -> bool {
    use crate::ast::ImportItems;
    let field = |s: ck::StructId| types.structs[s.0 as usize].field_index(name).is_some();
    if sig.recv.is_some_and(field) || sig.params.iter().any(|&(_, ty, open)| {
        open && types.source_record(ty).is_some_and(|(s, _)| field(s))
    }) { return true; }
    let module = &modules[sig.module];
    let declared = |m: &Module| m.decls.iter().any(|d| {
        matches!(d, Decl::Const { name: n, .. } | Decl::Global { name: n, .. } if n == name)
    });
    declared(module) || module.imports.iter().any(|imp| {
        let stem = imp.path.rsplit('/').next().unwrap_or_default();
        let alias = imp.alias.as_deref().unwrap_or_else(|| stem.strip_suffix(".qq").unwrap_or(stem));
        if alias == name && imp.path != "std/mem" { return true; }
        match &imp.items {
            ImportItems::None => return false,
            ImportItems::List(items) if !items.iter().any(|(n, _)| n == name) => return false,
            _ => {}
        }
        imp.target.is_some_and(|target| {
            let m = &modules[exports.owner(target, name)];
            !m.hides(module, name) && declared(m)
        })
    })
}

// Pick an import name that remains usable throughout the function. Only
// visit bindings when a replacement diagnostic needs a concrete example.
struct SlotNames<'a> {
    checked: &'a ck::Checked,
    locals: Vec<&'a str>,
    mem: bool,
    slots: bool,
}

impl<'a> crate::ast::visit::Visit<'a> for SlotNames<'a> {
    fn arena(&self) -> &'a crate::ast::Arena { &self.checked.program.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, name: &'a str) {
        self.mem |= name == "mem";
        self.slots |= name == "slots";
    }
    fn bind_typed(&mut self, name: &'a str, _: Option<&'a crate::ast::TypeExpr>) { self.assign(name); }
    fn open_fields(&mut self, value: ExprId) {
        let types = &self.checked.types;
        let ty = self.checked.ty_of(value);
        if ty != ck::fx::NO_TY && let Some((s, _)) = types.source_record(ty) {
            let record = &types.structs[s.0 as usize];
            self.mem |= record.field_index("mem").is_some();
            self.slots |= record.field_index("slots").is_some();
        }
    }
    fn expr(&mut self, id: ExprId) {
        if !self.mem || !self.slots { self.children(self.arena().get_expr(id).0); }
    }
}

fn slot_hint(
    checked: &ck::Checked, sig: &ck::FnSig,
    arg: &str, rhs: Option<&ck::ExprRes>, swap: bool, view: bool,
) -> String {
    use crate::ast::visit::Visit;
    let mut names = SlotNames { checked, locals: Vec::new(), mem: false, slots: false };
    for p in &sig.params { names.assign(&p.0); }
    if let Some(body) = checked.fn_bodies.iter().find(|b| b.0 == sig.id) { names.block(&body.4); }
    replacement_hint(arg, rhs, swap, view, |name| {
        occupied(&checked.types, sig, &checked.program.modules, &checked.exports, name)
            || if name == "mem" { names.mem } else { names.slots }
    })
}

impl ck::Checked {
    pub(in crate::check) fn slot_replacement(
        &self, id: ExprId, value: u32, fid: u32, method: impl Fn(ck::TyId) -> Option<ck::FnId>,
    ) -> Option<String> {
        let arena = &self.program.arena;
        let (_, arg) = direct_slot(arena, &self.types, id, self.expr_res.get(&id), Some(()), |base| {
            let ck::Expr::Ident(name) = &arena.exprs.get(base.0 as usize)?.0 else { return None };
            Some(((), name.as_str()))
        })?;
        let ty = self.ty_of(id);
        let rhs = self.expr_res.get(&ExprId(value)).filter(|_| self.ty_of(ExprId(value)) == ty);
        let view = returns_view(&self.types, &self.program.modules, ty);
        let cleanup = if view { None } else {
            cleanup_note(ty, &self.types, &self.program.modules, &self.fns, &self.drops, method)
        };
        let hint = slot_hint(self, self.fns.get(fid as usize)?, &arg, rhs, cleanup.is_none(), view);
        Some(hint + cleanup.as_deref().unwrap_or_default())
    }

    pub(in crate::check) fn vector_replacement(
        &self, id: u32, value: u32, method: impl Fn(ck::TyId) -> Option<ck::FnId>,
    ) -> Option<String> {
        vector_hint(&self.program.arena, (&self.types, &self.readonly_places), (ExprId(id), ExprId(value)),
            |e| self.expr_res.get(&e), |e| self.ty_of(e), |t| self.vec_buf_elem(t).map(|(_, _, ty)| ty),
            |item| cleanup_note(item, &self.types, &self.program.modules, &self.fns, &self.drops, method))
    }
}

// Only the resolved standard vector has the replacement and cleanup contract.
// Do not change evaluation order by moving arbitrary expressions into a call.
fn vector_hint<'a>(
    arena: &crate::ast::Arena, (types, readonly): (&ck::TypeArena, &crate::check::fx::FxSet<ExprId>),
    (id, value): (ExprId, ExprId), res: impl Fn(ExprId) -> Option<&'a ck::ExprRes>,
    ty: impl Fn(ExprId) -> ck::TyId,
    elem: impl Fn(ck::TyId) -> Option<ck::TyId>, note: impl FnOnce(ck::TyId) -> Option<String>,
) -> Option<String> {
    use ck::{Expr, ExprRes, Ty, fx::NO_TY};
    let (Expr::Index { base, idx, checked: false }, _) = arena.exprs.get(id.0 as usize)? else { return None };
    let (base, idx) = (*base, *idx);
    let mutable = |e| ty(e) != NO_TY && !matches!(types.get(ty(e)), Ty::Ptr { is_const: true, .. });
    if readonly.contains(&base) || !mutable(base) { return None; }
    let item = elem(ty(base))?;
    if item == types.u8_ || types.layout(item).size == 0 || ty(idx) != types.u64_ { return None; }
    let local = |e: ExprId| match (&arena.exprs.get(e.0 as usize)?.0, res(e)?) {
        (Expr::Ident(name), ExprRes::Local(_)) => Some(name.as_str()),
        _ => None,
    };
    let receiver = match (&arena.exprs.get(base.0 as usize)?.0, res(base)?) {
        (Expr::Field { base: root, name }, ExprRes::FieldAccess(s, _)) if mutable(*root)
            && !types.structs[s.0 as usize].packed => format!("{}.{name}", local(*root)?),
        (Expr::Ident(name), ExprRes::SelfField(s, _)) if !types.structs[s.0 as usize].packed => name.clone(),
        _ => local(base)?.to_owned(),
    };
    let index = match &arena.exprs.get(idx.0 as usize)?.0 {
        Expr::Int(n) => n.to_string(),
        _ => local(idx)?.to_owned(),
    };
    let rhs = local(value)?;
    if ty(value) != item { return None; }
    let reason = "cannot drop the old value automatically";
    Some(match note(item) {
        Some(suffix) => format!("{reason} (use '{receiver}.set({index}, {rhs})' to replace the element \
            and drop its previous value){suffix}"),
        None => format!("{reason} (use '{receiver}.replace({index}, {rhs})' and return \
            the old element or handle its cleanup explicitly)"),
    })
}
