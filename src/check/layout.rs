//! Order long dependency chains by concrete by-value fields and the constants
//! used for lengths. Short chains keep the ordinary declaration scan.
use super::collect::Checker;
use super::fx::*;
use super::*;

/// Struct and enum indices share one by-value graph. Optional and fixed
/// array elements embed the inner type. Layout cycle checks include empty arrays.
pub(super) fn value_node(types: &TypeArena, mut ty: TyId, include_empty: bool) -> Option<usize> {
    if ty == NO_TY { return None; }
    loop {
        match *types.get(ty) {
            Ty::Struct(s) => return Some(s.0 as usize),
            Ty::Enum(e) => return Some(types.structs.len() + e.0 as usize),
            Ty::Array { len: 0, .. } if !include_empty => return None,
            Ty::Array { inner, .. } | Ty::Opt(inner) => ty = inner,
            _ => return None,
        }
    }
}

impl Checker<'_> {
    fn array_int_len(&mut self, ty: TyId, raw: u64, exact: Option<super::consts::ExactInt>, span: Span, size_span: Span, report: bool) -> Option<u64> {
        let overflow = exact.is_some_and(|v| v.ovf);
        let invalid = exact.map_or_else(|| self.types.is_signed(ty) && (raw as i64) < 0, |v| !v.fits(64, false));
        if invalid {
            if report {
                if overflow { self.diags.error("E117", size_span, "array type exceeds maximum size of 1 GiB"); }
                else { self.diags.error("E015", span, "array length cannot be negative"); }
            }
            None
        } else { Some(exact.map_or(raw, |v| v.mag)) }
    }

    // A qualified constant keeps its spelling even before its value is ready.
    fn count_bound(&self, mi: usize, base: &str, prop: &str) -> bool {
        matches!(prop, "field_count" | "variant_count") && self.lookup_member_mod(mi, base, prop).is_none_or(|m| {
            !self.modules[m].decls.iter().any(|d| matches!(d, Decl::Const { name, .. } if name == prop))
        })
    }

    pub(super) fn resolve_array_len(
        &mut self, arena: &Arena, mi: usize, len: &ArrayLen, span: Span, subst: Option<&FxMap<String, TyId>>, report: bool,
    ) -> Option<u64> {
        if let ArrayLen::Prop(base, prop) = len {
            let ty = match prop.as_str() {
                "size" | "align" => Some(self.resolve_named_type(mi, base, span, subst, (report, false))),
                _ if self.count_bound(mi, base, prop) => self.const_type_name(mi, base, span, report, subst).ok()?,
                _ => None,
            };
            if let Some(ty) = ty {
                use super::reflect::PropSite;
                let reflected = subst.is_some_and(|s| s.contains_key(base));
                let site = if reflected { PropSite::Reflected } else { PropSite::Const };
                if let Some((_, ConstVal::Int(n))) = self.eval_type_prop(ty, prop, site, (span, report)).ok()? {
                    return Some(n as u64);
                }
                if report {
                    self.diags.error("E116", span, format!("array length '{base}.{prop}' must be an integer"));
                }
                return None;
            }
        }
        match len {
            ArrayLen::Lit(n) => Some(*n),
            ArrayLen::Const(name) if name == "_" => {
                if report { self.diags.error("E116", span, "inferred array length '_' is only allowed on const arrays"); }
                None
            }
            ArrayLen::Prop(base, prop) if prop == "len" => {
                let owner = if self.has_non_fn_value(mi, base) { Some(mi) }
                    else { self.resolve_imported_mod(mi, base, span, report, Self::has_non_fn_value).ok()? };
                let Some(owner) = owner else {
                    if report { self.diags.error("E108", span, format!("unknown array length constant '{base}'")); }
                    return None;
                };
                if let Some((ConstVal::Int(n), _, _, _)) = self.const_array_len(owner, base) { return Some(n as u64); }
                if let Some(&(ty, raw, _)) = self.consts[owner].get(base) && ty == self.types.str_
                    && let Some(s) = self.const_strs.get(raw as usize) { return Some(s.len() as u64); }
                if report { self.diags.error("E116", span, format!("array length '{base}.len' requires a constant string or array")); }
                None
            }
            ArrayLen::Const(name) | ArrayLen::Prop(_, name) => {
                let value = if let ArrayLen::Prop(base, _) = len {
                    let Some(m) = self.lookup_member_mod(mi, base, name) else {
                        if report {
                            self.diags.error("E015", span, "expected T.size, T.align or NAME.len for array length");
                        }
                        return None;
                    };
                    self.consts[m].get(name).map(|&(ty, raw, _)| (ty, raw, m))
                } else { self.lookup_const_val(mi, name, span, report).ok()? };
                if let Some((ty, raw, m)) = value {
                    if let ArrayLen::Prop(..) = len && !self.check_privacy(mi, m, name, span, report) {
                        return None;
                    }
                    if self.types.is_int(ty) {
                        let exact = self.const_untyped[m].get(name).copied();
                        return self.array_int_len(ty, raw, exact, span, span, report);
                    }
                }
                if report {
                    let label = if let ArrayLen::Prop(base, _) = len { format!("{base}.{name}") } else { name.clone() };
                    if value.is_none() {
                        self.diags.error("E108", span, format!("unknown array length constant '{label}'"));
                    } else {
                        self.diags.error("E116", span, format!("array length constant '{label}' must be an integer"));
                    }
                }
                None
            }
            ArrayLen::Expr(eid) => {
                let prev = self.diags.items.len();
                let Some((cv, ty, exact, _)) = self.eval_const_as(arena, mi, *eid, report, None, subst) else {
                    if report && self.diags.items.len() == prev {
                        self.diags.error("E124", arena.get_expr(*eid).1, "array length must be a compile-time constant");
                    }
                    return None;
                };
                if !self.types.is_int(ty) {
                    if report { self.diags.error("E116", arena.get_expr(*eid).1, "array length must be an integer"); }
                    return None;
                }
                match cv {
                    ConstVal::Int(v) => self.array_int_len(ty, v as u64, exact, arena.get_expr(*eid).1, span, report),
                    _ => None,
                }
            }
        }
    }

    pub(super) fn resolve_types_and_consts(&mut self, arena: &Arena, modules: &[Module], aliases: Option<&super::err_alias::ErrAliasPlan<'_>>) {
        let (first_s, first_e) = (self.types.structs.len(), self.types.enums.len());
        let mut pending = None;
        let mut settled = false;
        let mut cyclic = false;
        for pass in 0..modules.iter().map(|m| m.decls.len()).sum::<usize>() + 8 {
            let source = self.step_types(arena, modules, false);
            let mono = self.step_mono_types_from(arena, first_s, first_e, false);
            let changed = source.is_some() | mono | self.step_consts(arena, modules, false);
            // A callable field needs its alias schema, and payload arrays can depend on these layouts.
            let alias = aliases.and_then(|plan| self.step_err_aliases(arena, plan, false));
            pending = source.or(alias).or(pending);
            if !changed && alias.is_none() { settled = true; break; }
            if pass == 3 {
                let mut deps = self.value_edges(false);
                self.postorder(&deps, true);
                if !self.reported_cycles.is_empty() { break; }
                cyclic = !self.order_layouts(arena, modules, &mut deps);
            }
            // Cyclic size equations may settle. Bound unstable retries
            // independently of unrelated declarations in the program.
            if cyclic && pass >= 64 { break; }
        }
        self.step_types(arena, modules, true);
        self.step_mono_types_from(arena, first_s, first_e, true);
        self.step_consts(arena, modules, true);
        self.check_type_cycles();
        if !settled && !self.diags.has_errors() && let Some(span) = pending.or_else(|| self.struct_spans.first().or(self.enum_spans.first()).copied()) {
            self.diags.error("E117", span, "type layout did not converge");
        }
    }

    // Keep an already diagnosed name available to body checking without publishing a constant value.
    pub(super) fn report_const(&mut self, arena: &Arena, mi: usize, d: &Decl) -> bool {
        let before = self.diags.items.len();
        let changed = self.step_const(arena, mi, d, true);
        if self.diags.items[before..].iter().any(|d| d.level == crate::span::Level::Error)
            && let Decl::Const { name, .. } = d
            && !self.has_const(mi, name) && !self.has_const_array(mi, name)
        {
            self.rejected_consts.entry(mi).or_default().insert(name.clone());
        }
        changed
    }

    pub(super) fn check_type_cycles(&mut self) {
        self.postorder(&self.value_edges(false), true);
    }

    // Layouts visit dependencies. Ownership facts flow to users.
    pub(super) fn value_edges(&self, for_owners: bool) -> Vec<Vec<usize>> {
        let ns = self.types.structs.len();
        let mut edges = vec![Vec::new(); ns + self.types.enums.len()];
        let mut add = |parent: usize, ty| {
            if let Some(child) = value_node(&self.types, ty, !for_owners) {
                if for_owners { edges[child].push(parent); } else { edges[parent].push(child); }
            }
        };
        for (i, s) in self.types.structs.iter().enumerate() {
            for f in &s.fields { add(i, f.ty); }
        }
        for (i, e) in self.types.enums.iter().enumerate() {
            for v in &e.variants { for f in &v.fields { add(ns + i, f.1); } }
        }
        edges
    }

    fn synthetic(&self, i: usize) -> bool {
        self.types.structs.get(i).is_some_and(|s| s.name.starts_with("__tup$"))
    }

    fn report_cycle(&mut self, i: usize) {
        let (node, name, span) = if let Some(s) = self.types.structs.get(i) {
            (TypeNode::Struct(StructId(i as u32)), s.generic_origin.as_ref().map_or(&s.name, |(_, n, _)| n), self.struct_spans[i])
        } else {
            let j = i - self.types.structs.len();
            let e = &self.types.enums[j];
            (TypeNode::Enum(EnumId(j as u32)), e.generic_origin.as_ref().map_or(&e.name, |(_, n, _)| n), self.enum_spans[j])
        };
        if self.reported_cycles.insert(node) {
            self.diags.error("E117", span, format!("recursive by-value type '{name}'"));
        }
    }

    // No native stack growth on long forward chains. Symbolic edges such as
    // a table's length are only ordering hints, never proof of a type cycle.
    fn postorder(&mut self, deps: &[Vec<usize>], structural: bool) -> (Vec<usize>, bool) {
        let mut acyclic = true;
        let mut state = vec![0u8; deps.len()];
        let mut stack = Vec::new();
        let mut order = Vec::new();
        for root in 0..deps.len() {
            if state[root] != 0 || (structural && self.synthetic(root)) { continue; }
            stack.push((root, 0));
            state[root] = 1;
            while let Some((node, field)) = stack.last_mut() {
                let Some(&next) = deps[*node].get(*field) else {
                    state[*node] = 2;
                    if !structural { order.push(*node); }
                    stack.pop();
                    continue;
                };
                *field += 1;
                if state[next] == 0 {
                    state[next] = 1;
                    stack.push((next, 0));
                } else if state[next] == 1 {
                    state[next] = 3;
                    acyclic = false;
                    if !structural { continue; }
                    let source = if self.synthetic(next) {
                        stack.iter().rev().map(|p| p.0).find(|&n| !self.synthetic(n)).unwrap_or(next)
                    } else { next };
                    self.report_cycle(source);
                }
            }
        }
        (order, acyclic)
    }

    fn order_layouts(&mut self, arena: &Arena, modules: &[Module], deps: &mut Vec<Vec<usize>>) -> bool {
        let ns = self.types.structs.len();
        let nt = deps.len();
        let mut jobs = vec![None; nt];
        let mut templates = FxMap::default();
        let mut names: Vec<FxMap<&str, usize>> = vec![FxMap::default(); modules.len()];
        for (mi, m) in modules.iter().enumerate() {
            for (di, d) in m.decls.iter().enumerate() {
                if self.is_dup(mi, di) { continue; }
                let (name, node) = match d {
                    Decl::Struct { name, type_params, .. } | Decl::Enum { name, type_params, .. } if !type_params.is_empty() => {
                        templates.insert((mi, name), (d, type_params));
                        continue;
                    }
                    Decl::Struct { name, .. } => (name, self.struct_map[mi][name].0 as usize),
                    Decl::Enum { name, .. } => (name, ns + self.enum_map[mi][name].0 as usize),
                    Decl::Const { name, .. } => {
                        deps.push(Vec::new());
                        jobs.push(None);
                        (name, jobs.len() - 1)
                    }
                    _ => continue,
                };
                names[mi].insert(name, node);
                jobs[node] = Some((mi, d, None));
            }
        }
        for (i, origin) in self.types.structs.iter().map(|s| &s.generic_origin)
            .chain(self.types.enums.iter().map(|e| &e.generic_origin)).enumerate() {
            if let Some((mi, name, args)) = origin && let Some(&(d, params)) = templates.get(&(*mi, name)) {
                jobs[i] = Some((*mi, d, Some(Self::make_subst(params, args))));
            }
        }
        for (i, job) in jobs.iter().enumerate() {
            let Some(&(mi, d, ref subst)) = job.as_ref() else { continue };
            let lookup = |owner: usize, name: &str| {
                let find = |m: usize| names[self.exports.owner(m, name)].get(name).copied();
                find(owner).or_else(|| self.sel_imports[owner].get(name)?.iter().find_map(|&m| find(m)))
                    .or_else(|| self.glob_imports[owner].iter().find_map(|&m| find(m)))
            };
            let mut add = |name: &str, field: &str, type_arg: bool| {
                if type_arg
                    && let Some(&ty) = subst.as_ref().and_then(|s| s.get(name)) {
                    deps[i].extend(value_node(&self.types, ty, true));
                    return;
                }
                if !field.is_empty() && let Some(m) = self.lookup_member_mod(mi, name, field) {
                    deps[i].extend(lookup(m, field));
                }
                deps[i].extend(lookup(mi, name));
            };
            match d {
                Decl::Const { value, ty, .. } => {
                    if let Some(t) = ty { self.lengths(mi, arena, t, &mut add); }
                    Self::const_deps(arena, *value, false, &mut add);
                }
                Decl::Struct { fields, .. } => for f in fields { self.lengths(mi, arena, &f.ty, &mut add); },
                Decl::Enum { variants, .. } => for v in variants {
                    for f in &v.fields { self.lengths(mi, arena, &f.ty, &mut add); }
                },
                _ => {}
            }
        }
        let saved = self.mono_depth;
        let (order, acyclic) = self.postorder(deps, false);
        for i in order {
            if i < ns && self.synthetic(i) {
                self.layout_inline_record(StructId(i as u32));
                continue;
            }
            let Some((mi, d, subst)) = jobs[i].take() else { continue };
            match d {
                Decl::Const { .. } => { self.step_const(arena, mi, d, false); }
                Decl::Struct { fields, .. } => {
                    let sid = StructId(i as u32);
                    self.mono_depth = u32::from(self.ty_mono_depth.get(&TypeNode::Struct(sid)).copied().unwrap_or(0));
                    self.layout_struct(arena, sid, mi, fields, subst.as_ref(), false);
                }
                Decl::Enum { variants, .. } => {
                    let j = i - ns;
                    let eid = EnumId(j as u32);
                    self.mono_depth = u32::from(self.ty_mono_depth.get(&TypeNode::Enum(eid)).copied().unwrap_or(0));
                    self.layout_enum(arena, eid, mi, variants, subst.as_ref(), false);
                }
                _ => {}
            }
            self.mono_depth = saved;
        }
        acyclic
    }

    fn const_deps(arena: &Arena, id: ExprId, as_path: bool, add: &mut impl FnMut(&str, &str, bool)) {
        match arena.get_expr(id).0 {
            Expr::Ident(name) => add(name, "", as_path),
            Expr::Field { base, name } => match arena.get_expr(*base).0 {
                Expr::Ident(owner) => add(owner, name, !as_path && super::reflect::is_any_type_prop(name)),
                // In m.Type.size or m.table.len the inner member belongs to the module.
                _ => Self::const_deps(arena, *base, true, add),
            },
            Expr::Unary { inner, .. } | Expr::Cast { inner, .. } => Self::const_deps(arena, *inner, false, add),
            Expr::Binary { lhs, rhs, .. } => {
                Self::const_deps(arena, *lhs, false, add);
                Self::const_deps(arena, *rhs, false, add);
            }
            Expr::Call { callee, args, .. } if matches!(args.len(), 1 | 2) => {
                let ty = matches!(arena.get_expr(*callee).0,
                    Expr::Ident(f) if args.len() == 1 && matches!(f.as_str(), "sizeof" | "alignof"));
                for a in args { Self::const_deps(arena, a.value, ty, add); }
            }
            Expr::StructLit { ty: Some(TypeExpr::Tuple(_)), fields } if as_path => {
                for f in fields { Self::const_deps(arena, f.value, true, add); }
            }
            Expr::ArrayLit(items) => for &item in items { Self::const_deps(arena, item, false, add); },
            _ => {}
        }
    }

    fn lengths(&self, mi: usize, arena: &Arena, ty: &TypeExpr, add: &mut impl FnMut(&str, &str, bool)) {
        match ty {
            TypeExpr::Array { inner, len } => {
                match len {
                    ArrayLen::Const(name) => add(name, "", false),
                    ArrayLen::Prop(name, prop) => {
                        let ty = matches!(prop.as_str(), "size" | "align") || self.count_bound(mi, name, prop);
                        add(name, prop, ty);
                    }
                    ArrayLen::Expr(eid) => Self::const_deps(arena, *eid, false, add),
                    ArrayLen::Lit(_) => {}
                }
                self.lengths(mi, arena, inner, add);
            }
            TypeExpr::Opt(inner) => self.lengths(mi, arena, inner, add),
            TypeExpr::Generic { args, .. } | TypeExpr::Tuple(args) => {
                for arg in args { self.lengths(mi, arena, arg, add); }
            }
            _ => {}
        }
    }
    pub(super) fn layout_struct(&mut self, arena: &Arena, sid: StructId, mi: usize, fields: &[FieldDecl],
        subst: Option<&FxMap<String, TyId>>, report: bool) -> bool {
        let i = sid.0 as usize;
        if self.types.structs[i].opaque { return false; }
        let packed = self.types.structs[i].packed;
        let (mut off, mut align, mut infos, mut ovf) = (0, 1, Vec::with_capacity(fields.len()), false);
        for (j, f) in fields.iter().enumerate() {
            let ty = self.resolve_type_impl(arena, mi, &f.ty, f.span, subst, report);
            let offset = place_field(self.types.layout(ty), packed, &mut off, &mut align, &mut ovf);
            if f.is_pkg { self.pkg_fields.insert((sid, j)); }
            if f.readonly { self.readonly_fields.insert((sid, j)); }
            infos.push(StructFieldInfo { name: f.name.clone(), ty, offset });
        }
        let cur = &mut self.types.structs[i];
        let size = align_up(off, align);
        if report && (ovf || size > MAX_TYPE_BYTES) {
            let nm = cur.generic_origin.as_ref().map_or(&cur.name, |(_, n, _)| n);
            self.diags.error("E117", self.struct_spans[i], format!("struct '{nm}' exceeds maximum size of 1 GiB"));
        }
        let layout = Layout { size: if ovf || size > MAX_TYPE_BYTES { 0 } else { size }, align };
        let changed = cur.layout != layout || cur.fields.len() != infos.len()
            || cur.fields.iter().zip(&infos).any(|(a, b)| a.ty != b.ty || a.offset != b.offset);
        (cur.fields, cur.layout) = (infos, layout);
        changed
    }

    pub(super) fn layout_enum(&mut self, arena: &Arena, eid: EnumId, mi: usize, variants: &[EnumVariant],
        subst: Option<&FxMap<String, TyId>>, report: bool) -> bool {
        let i = eid.0 as usize;
        if !self.types.enums[i].is_tagged { return false; }
        let tag = self.types.enums[i].tag_size();
        let (mut end, mut align, mut infos, mut ovf) = (tag, tag, Vec::with_capacity(variants.len()), false);
        for v in variants {
            let (mut off, mut fields) = (tag, Vec::with_capacity(v.fields.len()));
            for f in &v.fields {
                let ty = self.resolve_type_impl(arena, mi, &f.ty, f.span, subst, report);
                let offset = place_field(self.types.layout(ty), false, &mut off, &mut align, &mut ovf);
                fields.push((f.name.clone(), ty, offset));
            }
            end = end.max(off);
            infos.push(fields);
        }
        let cur = &mut self.types.enums[i];
        let size = align_up(end, align);
        if report && (ovf || size > MAX_TYPE_BYTES) {
            let nm = cur.generic_origin.as_ref().map_or(&cur.name, |(_, n, _)| n);
            self.diags.error("E117", self.enum_spans[i], format!("enum '{nm}' exceeds maximum size of 1 GiB"));
        }
        let layout = Layout { size: if ovf || size > MAX_TYPE_BYTES { 4 } else { size }, align };
        let mut changed = cur.layout != layout;
        for (v, fields) in cur.variants.iter_mut().zip(infos) {
            changed |= v.fields.len() != fields.len()
                || v.fields.iter().zip(&fields).any(|(a, b)| a.1 != b.1 || a.2 != b.2);
            v.fields = fields;
        }
        cur.layout = layout;
        changed
    }
}

fn place_field(fl: Layout, packed: bool, end: &mut u64, align: &mut u64, overflow: &mut bool) -> u64 {
    let a = if packed { 1 } else { fl.align.max(1) };
    *align = (*align).max(a);
    let offset = align_up(*end, a);
    let size = offset.saturating_add(fl.size);
    *overflow |= size > MAX_TYPE_BYTES;
    *end = size.min(MAX_TYPE_BYTES);
    offset
}
