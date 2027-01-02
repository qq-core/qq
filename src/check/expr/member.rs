use super::{MODE_BRACED_FALLBACK, MODE_PEER};
use crate::ast::{Arena, AssignOp, Expr, ExprId, LitField, StmtId, TypeExpr};
use crate::check::collect::Checker;
use crate::check::fx::{FnCtx, ImplicitField, MODE_CALLEE, MODE_STMT, MODE_VAL, NO_TY};
use crate::check::ExprRes;
use crate::span::Span;
use crate::types::{Effects, StructId, Ty, TyId};

impl Checker<'_> {
    pub(super) fn check_field(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, base: ExprId, name: &str, exp: (Option<TyId>, u8)) -> TyId {
        let (span, as_callee) = (arena.get_expr(id).1, exp.1 & MODE_CALLEE != 0);
        if crate::check::reflect::is_any_type_prop(name)
            && let Some(ty) = self.resolve_type_expr_node(arena, ctx, base)
            && let Some((rty, cv)) = match self.eval_type_prop(ty, name, crate::check::reflect::PropSite::of(arena, base, &ctx.type_subst), (span, ctx.report)) {
                Ok(prop) => prop,
                Err(()) => return self.types.error,
            }
        {
            ctx.read_only.insert(id);
            if ctx.report {
                let res = match (name, cv) {
                    ("size", crate::check::fx::ConstVal::Int(v)) => ExprRes::TypeSize(v as u64),
                    ("align", crate::check::fx::ConstVal::Int(v)) => ExprRes::TypeAlign(v as u64),
                    (_, crate::check::fx::ConstVal::Int(v)) => ExprRes::Const(v as u64),
                    (_, crate::check::fx::ConstVal::Str(i)) => ExprRes::ConstStr(i),
                    (_, crate::check::fx::ConstVal::Float(f)) => ExprRes::FloatConst(f),
                };
                self.expr_res.insert(id, res);
            }
            return rty;
        }
        let prev_d = self.diags.items.len();
        if let Some((eid, idx)) = self.resolve_enum_field_base(arena, ctx, base, name, span) {
            return self.finish_enum_val(ctx, id, eid, idx, as_callee, span);
        }
        if self.diags.items.len() != prev_d { return self.types.error; }
        if let Some((tmi, _)) = self.as_mod_prefix(arena, ctx, base, name) {
            if let Some(t) = self.check_mod_value(ctx, id, tmi, name, exp, span) { return t; }
            if ctx.report { self.suggest_name(ctx, span, name, Some(tmi), as_callee); }
            return self.types.error;
        }
        let bt = self.check_expr(arena, ctx, base, None);
        if let Some(ty) = self.check_slice_field(arena, ctx, id, base, name, bt) { return ty; }
        if let Some(ty) = self.check_receiver_member(arena, ctx, id, (base, bt), name, as_callee) { return ty; }
        if (name == "size" || name == "align" || name == "has_close") && bt != self.types.error {
            ctx.read_only.insert(id);
            if name == "has_close" { let h = u64::from(self.has_close(bt)); if ctx.report { self.expr_res.insert(id, ExprRes::Const(h)); } return self.types.bool_; }
            if !self.require_value_layout(bt, span, ctx.report) { return self.types.error; }
            if ctx.report { let r = self.size_align_res(bt, name == "size"); self.expr_res.insert(id, r); }
            return self.types.u64_;
        }
        if ctx.report && bt != self.types.error {
            self.suggest_member(ctx, span, bt, name, None);
        }
        self.failed_projection(ctx, bt)
    }

    fn check_receiver_member(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId,
        (base, bt): (ExprId, TyId), name: &str, as_callee: bool) -> Option<TyId> {
        let span = arena.get_expr(id).1;
        let method = if let Some((s, _)) = self.types.source_record(bt) {
            if let Some(idx) = self.types.structs[s.0 as usize].field_index(name) {
                let ft = self.types.structs[s.0 as usize].fields[idx].ty;
                self.check_field_access(ctx, s, idx, ft, id, span);
                if ctx.report {
                    self.expr_res.insert(id, ExprRes::FieldAccess(s, idx));
                    if !ctx.in_probe && let Some(fid) = ctx.fn_id
                        && ft != NO_TY && matches!(self.types.get(ft), Ty::Struct(_) | Ty::Enum(_) | Ty::Opt(_) | Ty::Array { .. })
                        && matches!(self.types.get(bt), Ty::Struct(_)) && self.is_local_expr(base)
                    {
                        self.owned.field_reads.push((fid, bt, ft));
                    }
                }
                return Some(ft);
            }
            self.lookup_method(arena, s, name, &[], span, ctx.report)
        } else {
            let (eid, _) = self.types.enum_id_of(bt)?;
            self.lookup_enum_method(arena, eid, name, &[], span, ctx.report)
        };
        let Some(fid) = method else { return self.mono_limit_hit.then_some(self.types.error); };
        if !as_callee {
            if ctx.report { self.diags.error("E116", span, format!("method '{name}' must be called")); }
            return Some(self.types.error);
        }
        self.check_method_privacy(ctx.module, fid, name, span, ctx.report);
        self.record_caller(ctx, fid);
        if ctx.report { self.expr_res.insert(id, ExprRes::MethodCall { recv: base, func: fid }); }
        Some(self.fns[fid.0 as usize].ret)
    }

    pub(in crate::check) fn check_slice_field(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, base: ExprId, name: &str, bt: TyId) -> Option<TyId> {
        if (name == "len" || name == "ptr") && (self.types.is_slice_like(bt) || matches!(self.types.get(bt), Ty::Array { .. })) {
            ctx.read_only.insert(id);
            if name == "len" {
                if ctx.report {
                    let res = match self.expr_res.get(&base) {
                        Some(&ExprRes::ConstStr(i)) => ExprRes::Const(self.const_strs[i as usize].len() as u64),
                        _ => ExprRes::SliceLen,
                    };
                    self.expr_res.insert(id, res);
                }
                return Some(self.types.u64_);
            }
            ctx.used_effects = ctx.used_effects.union(Effects::MEM);
            if ctx.report { self.expr_res.insert(id, ExprRes::SlicePtr); }
            let is_c = matches!(self.types.get(bt), Ty::Str | Ty::Slice { is_const: true, .. }) || self.is_const_lvalue(arena, ctx, base);
            return Some(self.types.ptr(is_c, self.types.elem_ty(bt).unwrap_or(self.types.u8_)));
        }
        None
    }

    pub(super) fn check_struct_lit(&mut self, arena: &Arena, ctx: &mut FnCtx, ty: Option<&TypeExpr>,
        fields: &[LitField], (expected, mode): (Option<TyId>, u8), id: ExprId) -> TyId {
        let stmt = mode == MODE_STMT;
        let span = arena.get_expr(id).1;
        if matches!(ty, Some(TypeExpr::Tuple(v)) if v.is_empty()) {
            return self.check_tuple_lit(arena, ctx, fields, expected, span);
        }
        let st = match ty {
            Some(te) => self.resolve_type_ctx(arena, ctx, te, span),
            None => self.unwrap_exp(expected).unwrap_or(self.types.error),
        };
        let Some((sid, false)) = self.types.source_record(st) else {
            let untyped = ty.is_none() && expected.is_none();
            let report = ctx.report && (st != self.types.error || untyped);
            let colon = if report && ty.is_none() && !matches!(self.types.get(st), Ty::Array { .. }) {
                arena.closure_record_colons.get(&(span.file, span.start))
            } else { None };
            // Explain a block parsed as a literal before reporting unresolved field values.
            let scope = report && untyped && stmt && fields.iter().any(|f| f.name.is_some());
            if let Some(&at) = colon {
                self.diags.error("E116", at, "A struct literal needs a struct result type. For a braced closure body, remove ':'");
            } else if scope { self.scope_error(span); }
            // Keep checking field values without reporting a missing context at every nested literal.
            let before = self.diags.items.len();
            for lf in fields { self.check_expr(arena, ctx, lf.value, Some(self.types.error)); }
            if report && colon.is_none() && !scope {
                if untyped && before == self.diags.items.len() {
                    if self.if_block_error(arena, id, fields, stmt) { return self.types.error; }
                    if stmt && self.call_only_scope(arena, span, fields) {
                        self.scope_error(span);
                        return self.types.error;
                    }
                }
                if ty.is_none() && let Ty::Array { inner, .. } = *self.types.get(st) {
                    let zeroed = fields.is_empty() && (self.types.is_int(inner) || self.types.is_float(inner));
                    self.array_literal_error(span, st, zeroed);
                } else if ty.is_none() && mode & MODE_BRACED_FALLBACK != 0
                    && self.sm.files.get(span.file.0 as usize)
                        .and_then(|f| f.src.as_bytes().get(span.start as usize)) == Some(&b'{') {
                    let mut msg =
                        "'??' needs a fallback value or a braced block with a direct exit such as 'fail tag'"
                            .to_owned();
                    if let [field] = fields && field.name.is_none() {
                        let value = self.expr_ty[field.value.0 as usize];
                        if value != NO_TY && value != self.types.error && value != self.types.void
                            && (untyped || value == st) {
                            msg.push_str(". For a value, remove the braces");
                        }
                    }
                    self.diags.error("E116", span, msg);
                } else {
                    self.diags.error("E116", span, "struct literal requires a struct type");
                }
            }
            return self.types.error;
        };
        let si = sid.0 as usize;
        if self.struct_lit_needs_mem(ctx.module, sid, fields) { ctx.used_effects = ctx.used_effects.union(Effects::MEM); }
        let mut used = if ctx.report { vec![false; self.types.structs[si].fields.len()] } else { Vec::new() };
        let (mut skipped, mut skip_next) = (0, false);
        let mut occupied = None;
        for (source_i, lf) in fields.iter().enumerate() {
            if std::mem::take(&mut skip_next) { skipped += 1; continue; }
            let i = source_i - skipped;
            let fspan = arena.get_expr(lf.value).1;
            let info = &self.types.structs[si];
            let (slot, recovery) = self.record_field_slot(arena, ctx, sid, fields, (source_i, i));
            let ft = slot.map_or(self.types.error, |k| info.fields[k].ty);
            if ctx.report {
                if let Some(k) = slot {
                    if used[k] { self.diags.error("E108", lf.key_span(span.file, fspan), format!("duplicate struct field '{}'", info.fields[k].name)); }
                    used[k] = true;
                    let key = lf.key_span(span.file, fspan);
                    if self.check_field_privacy(ctx, sid, k, key, false) {
                        self.diags.error("E114", key, format!("cannot initialize readonly field '{}' outside its defining module", self.types.structs[si].fields[k].name));
                    }
                } else {
                    let name = lf.name.as_deref();
                    let slots: &[bool] = if name.is_some() {
                        occupied.get_or_insert_with(|| self.record_field_order(arena, ctx, sid, fields))
                    } else { &[] };
                    let key = lf.key_span(span.file, fspan);
                    self.suggest_literal_field(ctx, st, (key, fspan), name, slots);
                }
            }
            if let Some(ids) = recovery {
                self.array_literal_error(fspan, ft, true);
                for id in ids { self.expr_ty[id.0 as usize] = self.types.error; }
                skip_next = true;
            } else {
                let mark = self.diags.items.len();
                self.check_initializer(arena, ctx, lf.value, Some(ft), fspan);
                if ctx.report && ft != self.types.void && ft != self.types.error && mark < self.diags.items.len()
                    && let Some((at, assignment, name)) = self.record_shorthand(arena, ctx, sid, fields, source_i, ft)
                    // A mismatch in another arm would remain after inserting the comma.
                    && !self.diags.items[mark..].iter().any(|d| d.code == "E116" &&
                        (d.span.file != at.file || d.span.start != at.start && d.span.start != assignment.start))
                    && let Some(diag) = self.diags.items[mark..].iter_mut().find(|d| {
                        let prefix = if at.start == fspan.start { "type mismatch: expected '" } else { "incompatible branch types: expected '" };
                        d.code == "E116" && d.span.file == at.file && d.span.start == at.start
                            && d.msg.starts_with(prefix) && d.msg.ends_with("', got 'void'")
                    })
                {
                    use std::fmt::Write as _;
                    let _ = write!(diag.msg, ". If '={name}' is a record field, add a comma before it");
                }
            }
        }
        st
    }

    fn record_shorthand<'a>(&self, arena: &'a Arena, ctx: &FnCtx, sid: StructId, fields: &[LitField], i: usize, ft: TyId)
        -> Option<(Span, Span, &'a str)> {
        use crate::ast::Stmt;
        let (Expr::IfExpr { then_body, elifs, else_body, .. }, root) = arena.get_expr(fields[i].value) else { return None };
        let file = self.sm.files.get(root.file.0 as usize)?;
        let line = file.line_number(root.start);
        let raw = &file.src;
        let mut arms = (then_body, elifs, else_body);
        let mut site = root;
        let (target, value, assignment) = loop {
            let (first, rest, tail) = arms;
            let [stmt] = tail.as_slice() else { return None };
            let (s, at) = arena.get_stmt(*stmt);
            if at.file != root.file || file.line_number(at.start) != line || !inline_else_at(raw, at.start as usize) {
                return None;
            }
            // An exiting arm leaves the value requirement at the enclosing expression.
            if !self.stmts_diverge(arena, first) || rest.iter().any(|(_, _, b)| !self.stmts_diverge(arena, b)) {
                site = at;
            }
            arms = match s {
                Stmt::If { then_body, elifs, else_body, .. } => (then_body, elifs, else_body),
                Stmt::Expr(e) if let Expr::IfExpr { then_body, elifs, else_body, .. } = arena.get_expr(*e).0 =>
                    (then_body, elifs, else_body),
                Stmt::Assign { target, op: AssignOp::Set, value } => {
                    if matches!(arena.get_expr(*target).0, Expr::Ident(n) if n == "_")
                        || matches!(self.expr_res.get(target), Some(ExprRes::Local(n)) if ctx.local(n).is_none())
                    { return None; }
                    break (*target, *value, at);
                }
                _ => return None,
            };
        };
        let (Expr::Ident(name), rhs) = arena.get_expr(value) else { return None };
        let (start, end) = (rhs.start as usize, rhs.end as usize);
        if rhs.file != root.file || file.line_number(rhs.start) != line || start < 2
            || !raw.as_bytes().get(start - 2..start).is_some_and(|p| matches!(p, [b' ' | b'\t', b'=']))
        { return None; }
        if raw.get(start..end)? != name { return None; }
        let after = record_tail(raw.get(end..)?);
        let rest = &fields[i + 1..];
        if let Some(next) = rest.first() {
            if rest.iter().any(|f| f.name.is_none()) { return None; }
            if !after.starts_with(',') {
                let key = after.strip_prefix('=').map_or(after, record_tail);
                if raw.len() - key.len() != next.name_start as usize { return None; }
            }
        } else if !after.starts_with([',', '}']) { return None; }
        let info = &self.types.structs[sid.0 as usize];
        let slot = info.field_index(name)?;
        let fits = |id: ExprId, to| {
            let ty = self.expr_ty[id.0 as usize];
            ty != NO_TY && ty != self.types.error && to != NO_TY && to != self.types.error && self.types.can_widen(ty, to)
        };
        if !fits(target, ft) || !fits(value, info.fields[slot].ty) || self.field_hidden(ctx.module, sid, slot)
            || (ctx.module != info.module && self.readonly_fields.contains(&(sid, slot)))
            || self.record_field_order(arena, ctx, sid, fields)[slot]
        { return None; }
        Some((site, assignment, name))
    }

    fn record_field_slot(&self, arena: &Arena, ctx: &FnCtx, sid: StructId, fields: &[LitField],
        (source, pos): (usize, usize)) -> (Option<usize>, Option<[ExprId; 4]>) {
        let info = &self.types.structs[sid.0 as usize];
        let lf = &fields[source];
        let slot = match &lf.name { Some(n) => info.field_index(n), None => (pos < info.fields.len()).then_some(pos) };
        let recovery = if ctx.report && let (Some(k), Some(next)) = (slot, fields.get(source + 1)) {
            let following = info.fields.get(pos + 1).map(|f| f.ty);
            self.zero_array_initializer(arena, ctx, (lf.value, next), info.fields[k].ty, following)
        } else { None };
        (slot, recovery)
    }

    // Compute the occupied slots on the first invalid field, before offering a name edit.
    fn record_field_order(&self, arena: &Arena, ctx: &FnCtx, sid: StructId, fields: &[LitField]) -> Vec<bool> {
        let mut occupied = vec![false; self.types.structs[sid.0 as usize].fields.len()];
        let (mut source, mut pos) = (0, 0);
        while source < fields.len() {
            let (slot, recovery) = self.record_field_slot(arena, ctx, sid, fields, (source, pos));
            if let Some(k) = slot { occupied[k] = true; }
            source += 1 + usize::from(recovery.is_some());
            pos += 1;
        }
        occupied
    }

    // `byte[32]{}` can also be an index and an adjacent positional record.
    fn zero_array_initializer(&self, arena: &Arena, ctx: &FnCtx, (value, next): (ExprId, &LitField),
        expected: TyId, following_ty: Option<TyId>) -> Option<[ExprId; 4]> {
        let (expr, span) = arena.get_expr(value);
        let Expr::Index { base, idx, checked: false } = *expr else { return None };
        let Ty::Array { inner, .. } = *self.types.get(expected) else { return None };
        if next.name.is_some() || !matches!(arena.get_expr(idx).0, Expr::Int(_)) { return None; }
        let (brace, right) = arena.get_expr(next.value);
        if span.file != right.file || span.end != right.start
            || !matches!(brace, Expr::StructLit { ty: None, fields } if fields.is_empty())
        { return None; }
        if self.unwrap_exp(following_ty).and_then(|t| self.types.source_record(t)).is_some_and(|(_, p)| !p) {
            return None;
        }
        let (base_expr, left) = arena.get_expr(base);
        let Expr::Ident(name) = base_expr else { return None };
        if span.start != left.start || self.types.scalar_by_name(name) != Some(inner)
            || !(self.types.is_int(inner) || self.types.is_float(inner))
        { return None; }
        let raw = self.sm.files.get(span.file.0 as usize)?.src.as_bytes();
        let written = raw.get(span.start as usize..span.end as usize)?;
        if raw.get(right.start as usize) != Some(&b'{') || raw.get(left.end as usize) != Some(&b'[')
            || written.last() != Some(&b']')
        { return None; }
        if ctx.lookup(name).is_some() || ctx.lookup_capture(name).is_some()
            || self.lookup_implicit_field(ctx, name).is_some() || self.has_value(ctx.module, name)
            || !matches!(self.find_imported_mod_ro(ctx.module, name, Self::has_value), Ok(None))
        { return None; }
        Some([value, base, idx, next.value])
    }

    fn array_literal_error(&mut self, span: Span, ty: TyId, zeroed: bool) {
        let array = self.types.display(ty);
        let msg = if zeroed {
            format!("declare a zeroed local as 'buf {array}' or list the array elements in '[...]'")
        } else {
            format!("expected '{array}' (use '[...]' for array elements)")
        };
        self.diags.error("E116", span, msg);
    }

    pub(super) fn check_array_lit(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, elems: &[ExprId], exp_in: Option<TyId>) -> TyId {
        if let Some(vt) = exp_in && let Some(et) = self.vec_lit_elem(vt) {
            if !elems.is_empty() { ctx.used_effects = ctx.used_effects.union(Effects::ALLOC); }
            for &el in elems {
                let t = self.check_expr(arena, ctx, el, Some(et));
                self.check_compat_expr(arena, ctx, el, t, et, arena.get_expr(el).1);
            }
            if !ctx.in_probe && !self.pending_vec_lit.iter().any(|&(e, _, _)| e == id) {
                self.pending_vec_lit.push((id, et, ctx.fn_id));
            }
            return vt;
        }
        let elem_exp = exp_in.and_then(|t| match *self.types.get(t) {
            Ty::Array { inner, .. } | Ty::Slice { inner, .. } => Some(inner),
            Ty::Bytes | Ty::Str => Some(self.types.u8_),
            _ => None,
        });
        if elems.is_empty() { return self.types.array(elem_exp.unwrap_or(self.types.u64_), 0); }
        let best = if elem_exp.is_none() && elems.len() > 1 { self.best_array_elem(arena, ctx, elems) } else { 0 };
        let ft = self.check_expr(arena, ctx, elems[best], elem_exp);
        let mut et = elem_exp.unwrap_or(ft);
        for (i, &el) in elems.iter().enumerate() {
            if i == best { continue; }
            let (mode, exp) = if elem_exp.is_none() { (MODE_PEER, self.peer_exp(arena, ctx, el, et)) } else { (MODE_VAL, Some(et)) };
            let t = self.check_expr_inner(arena, ctx, el, exp, mode);
            if elem_exp.is_none() && t != self.types.error && self.types.can_widen(et, t) { et = t; }
        }
        if ctx.report && et == self.types.void {
            let bad = elems.iter().copied().find(|e| self.expr_ty[e.0 as usize] == et).unwrap_or(elems[best]);
            return self.value_error(ctx, arena.get_expr(bad).1);
        }
        // Later elements can widen a mutable view to a read-only one. Check
        // every conversion once, against the final element type.
        let view = self.types.is_slice_like(self.types.unwrap_opts(et));
        for &el in elems {
            let ty = self.expr_ty[el.0 as usize];
            self.closure_store(arena, ctx, el, et);
            if ty != et || view { self.check_compat_expr(arena, ctx, el, ty, et, arena.get_expr(el).1); }
        }
        self.types.array(et, elems.len() as u64)
    }

    pub(super) fn check_tuple_lit(&mut self, arena: &Arena, ctx: &mut FnCtx, fields: &[LitField], expected: Option<TyId>, span: Span) -> TyId {
        let tuple = self.unwrap_exp(expected).and_then(|ty| self.tuple_sid(ty))
            .filter(|sid| self.types.structs[sid.0 as usize].fields.len() == fields.len());
        let mut tys = Vec::with_capacity(fields.len());
        for (i, lf) in fields.iter().enumerate() {
            let exp_i = tuple.map(|sid| self.types.structs[sid.0 as usize].fields[i].ty);
            let vt = self.check_expr(arena, ctx, lf.value, exp_i);
            let fty = if let Some(et) = exp_i {
                self.check_compat_expr(arena, ctx, lf.value, vt, et, arena.get_expr(lf.value).1);
                et
            } else { vt };
            self.closure_store(arena, ctx, lf.value, fty);
            tys.push(fty);
        }
        self.checked_tuple(&tys, span, ctx.report)
    }

    pub(in crate::check) fn check_trust_block(&mut self, arena: &Arena, ctx: &mut FnCtx, is_arena: bool, body: &[StmtId], tail_exp: Option<TyId>) -> TyId {
        ctx.has_arena_trust |= is_arena;
        let (st, se) = (ctx.in_trust, ctx.used_effects);
        (ctx.in_trust, ctx.used_effects) = (true, Effects::EMPTY);
        ctx.push_scope();
        let ty = self.check_block(arena, ctx, body, tail_exp);
        ctx.pop_scope();
        if !ctx.in_probe {
            ctx.trust_blocks = ctx.trust_blocks.saturating_add(1);
            ctx.sole_write = ctx.trust_blocks == 1 && self.sync_write(arena, body);
        }
        ctx.used_effects = se.union(ctx.used_effects.diff(Effects::MEM));
        ctx.in_trust = st;
        ty
    }

    pub(in crate::check) fn field_hidden(&self, from: usize, sid: StructId, idx: usize) -> bool {
        let si = &self.types.structs[sid.0 as usize];
        si.module != from && !si.name.starts_with("__tup$")
            && (si.fields[idx].name.starts_with('_')
                || self.pkg_fields.contains(&(sid, idx)) && self.modules[si.module].outside(&self.modules[from]))
    }

    // Report visibility errors first. Only a visible field can impose readonly access.
    fn check_field_privacy(&mut self, ctx: &FnCtx, sid: StructId, idx: usize, span: Span, projection: bool) -> bool {
        let si = &self.types.structs[sid.0 as usize];
        if si.module == ctx.module { return false; }
        if !self.field_hidden(ctx.module, sid, idx) {
            return !self.readonly_fields.is_empty() && self.readonly_fields.contains(&(sid, idx));
        }
        if ctx.report {
            let name = &si.fields[idx].name;
            let span = if projection { self.written_name(span, name).unwrap_or(span) } else { span };
            self.privacy_error(si.module, &name.clone(), span);
            // A shorthand key and its implicit read share a token.
            if let [.., prev, last] = self.diags.items.as_slice()
                && prev.span == span && prev.code == last.code && prev.msg == last.msg {
                self.diags.items.pop();
            }
        }
        false
    }

    pub(in crate::check) fn check_field_access(&mut self, ctx: &mut FnCtx, sid: StructId, idx: usize, fty: TyId, id: ExprId, span: Span) {
        if self.check_field_privacy(ctx, sid, idx, span, true) { self.readonly_places.insert(id); }
        let si = &self.types.structs[sid.0 as usize];
        if !si.name.starts_with("__tup$") && si.module != ctx.module && self.modules[si.module].is_std
            && (matches!(self.types.get(fty), Ty::Ptr { .. }) || crate::check::safety::thread::is_uninit_struct(&self.types, self.mod_meta(), sid)
                || crate::check::safety::thread::is_interior_mut_struct(&self.types, self.mod_meta(), sid))
        {
            ctx.used_effects = ctx.used_effects.union(Effects::MEM);
        }
    }

    pub(in crate::check) fn check_ptr_assign(&mut self, ctx: &mut FnCtx, tt: TyId, op: AssignOp, span: Span) {
        if ctx.report && self.types.is_float(tt) && matches!(op, AssignOp::Rem | AssignOp::And | AssignOp::Or | AssignOp::Xor | AssignOp::Shl | AssignOp::Shr) {
            self.diags.error("E116", span, "invalid compound assignment operator on float");
        }
        if !matches!(self.types.get(tt), Ty::Ptr { .. }) { return; }
        if matches!(op, AssignOp::Add | AssignOp::Sub) { ctx.used_effects = ctx.used_effects.union(Effects::MEM); }
        else if ctx.report && matches!(op, AssignOp::Mul | AssignOp::Div | AssignOp::Rem | AssignOp::And | AssignOp::Or | AssignOp::Xor | AssignOp::Shl | AssignOp::Shr | AssignOp::Min | AssignOp::Max) {
            self.diags.error("E116", span, "invalid compound assignment operator on pointer type");
        }
    }

    #[inline]
    pub(in crate::check) fn check_implicit_field(&mut self, ctx: &mut FnCtx, im: ImplicitField, fty: TyId, id: ExprId, span: Span) {
        if let ImplicitField::WithField(_, sid, i) = im { self.check_field_access(ctx, sid, i, fty, id, span); }
    }
}

// Only trivia can intervene between the shorthand and the next field or delimiter.
fn record_tail(mut tail: &str) -> &str {
    loop {
        tail = tail.trim_start_matches([' ', '\t', '\r', '\n']);
        if !tail.starts_with("//") && !tail.starts_with('#') { return tail; }
        tail = tail.split_once('\n').map_or("", |(_, rest)| rest);
    }
}

// A grouped expression or braced body has its own assignment boundary.
fn inline_else_at(raw: &str, at: usize) -> bool {
    let Some(head) = raw.get(..at) else { return false };
    let Some(head) = head.trim_end_matches([' ', '\t']).strip_suffix(':') else { return false };
    let Some(head) = head.trim_end_matches([' ', '\t']).strip_suffix("else") else { return false };
    !head.as_bytes().last().is_some_and(|b| b.is_ascii_alphanumeric() || *b == b'_')
}
