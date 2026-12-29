use crate::ast::{Arena, ExprId};
use crate::check::collect::Checker;
use crate::check::fx::{BindingKind, FnCtx, MODE_CALLEE};
use crate::check::ExprRes;
use crate::span::Span;
use crate::types::{Effects, EnumId, Ty, TyId};

impl Checker<'_> {
    pub(super) fn finish_enum_val(
        &mut self, ctx: &FnCtx, id: ExprId, eid: EnumId, idx: usize, as_callee: bool, span: Span
    ) -> TyId {
        if ctx.report {
            let v = &self.types.enums[eid.0 as usize].variants[idx];
            if !as_callee && !v.fields.is_empty() {
                self.diags.error("E111", span, format!("variant '{}' expects {} argument(s)", v.name, v.fields.len()));
            }
            self.expr_res.insert(id, ExprRes::EnumVal(eid, idx as u32));
        }
        self.types.intern(Ty::Enum(eid))
    }

    pub(super) fn check_dot_ident(
        &mut self, ctx: &FnCtx, id: ExprId, vname: &str, exp_in: Option<TyId>, as_callee: bool, span: Span
    ) -> TyId {
        if let Some((eid, idx)) = self.resolve_dot_variant(ctx.module, vname, exp_in) {
            self.finish_enum_val(ctx, id, eid, idx, as_callee, span)
        } else {
            if ctx.report { self.suggest_dot(ctx.module, span, vname, exp_in); }
            self.types.error
        }
    }

    pub(super) fn check_mod_value(
        &mut self, ctx: &mut FnCtx, id: ExprId, tmi: usize, name: &str, exp: (Option<TyId>, u8), span: Span
    ) -> Option<TyId> {
        let as_callee = exp.1 & MODE_CALLEE != 0;
        if let Some(&gid) = self.global_map[tmi].get(name) {
            self.check_privacy(ctx.module, tmi, name, span, ctx.report);
            ctx.used_effects = ctx.used_effects.union(Effects::STATE);
            if ctx.report { self.expr_res.insert(id, ExprRes::Global(gid)); }
            return Some(self.global_ty(ctx, gid));
        }
        if let Some(&(ct, cv, _)) = self.consts[tmi].get(name) {
            ctx.read_only.insert(id);
            return Some(self.check_const_ref(ctx, id, tmi, name, ct, cv, exp, span));
        }
        if let Some(&idx) = self.const_array_map[tmi].get(name) {
            self.check_privacy(ctx.module, tmi, name, span, ctx.report);
            ctx.read_only.insert(id);
            if ctx.report { self.expr_res.insert(id, ExprRes::ConstArray(idx)); }
            return Some(self.const_arrays[idx as usize].ty);
        }
        if let Some(&fid) = self.fn_map[tmi].get(name) {
            self.check_privacy(ctx.module, tmi, name, span, ctx.report);
            if as_callee {
                self.record_caller(ctx, fid);
                if ctx.report { self.expr_res.insert(id, ExprRes::Fn(fid)); }
                return Some(self.fns[fid.0 as usize].ret);
            }
            return Some(self.fn_value(ctx, id, fid, exp.0, span));
        }
        if let Some(&eid) = self.extern_map[tmi].get(name) {
            self.check_privacy(ctx.module, tmi, name, span, ctx.report);
            if !as_callee {
                if ctx.report {
                    self.diags.error("E116", span, format!("extern function '{name}' must be called directly"));
                }
                return Some(self.types.error);
            }
            if ctx.report { self.expr_res.insert(id, ExprRes::ExternFn(eid)); }
            return Some(self.externs[eid.0 as usize].ret);
        }
        self.rejected_const_type(ctx, tmi, name, span)
    }

    pub(super) fn check_ident(
        &mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId,
        name: &str, (exp_in, mode): (Option<TyId>, u8), span: Span
    ) -> TyId {
        let as_callee = mode & MODE_CALLEE != 0;
        if let Some(&(_, ty, kind)) = ctx.local(name) {
            if ctx.report {
                self.expr_res.insert(id, ExprRes::Local(name.to_string()));
                if let BindingKind::MonoParam(i) = kind { ctx.generic_parameter_reads.insert(id, i); }
            }
            return ty;
        }
        if let Some((ci, t, is_s)) = ctx.lookup_capture(name) {
            if ctx.report { self.expr_res.insert(id, ExprRes::Capture(ci, is_s)); }
            return t;
        }
        if let Some(im) = self.lookup_implicit_field(ctx, name) {
            let t = self.implicit_field_ty(im);
            self.check_implicit_field(ctx, im, t, id, span);
            if ctx.report { self.expr_res.insert(id, self.implicit_to_res(ctx, im)); }
            return t;
        }
        if as_callee && let Some(sid) = ctx.recv
            && let Some(fid) = self.lookup_method(arena, sid, name, &[], span, ctx.report) {
            self.record_caller(ctx, fid);
            if ctx.report { self.expr_res.insert(id, ExprRes::Fn(fid)); }
            return self.fns[fid.0 as usize].ret;
        }
        if let Some(t) = self.check_mod_value(ctx, id, ctx.module, name, (exp_in, mode), span) { return t; }
        match self.resolve_imported_body(ctx, name, span, Self::has_value) {
            Ok(Some(tmi)) =>
                if let Some(t) = self.check_mod_value(ctx, id, tmi, name, (exp_in, mode), span) { return t; },
            Err(()) => return self.types.error,
            Ok(None) => {}
        }
        if as_callee && let Some(b) = self.resolve_builtin(name) {
            if ctx.report { self.expr_res.insert(id, ExprRes::Builtin(b)); }
            return self.types.u64_;
        }
        if ctx.report {
            if self.report_fn_pointer_capture(ctx, id, span, name, as_callee) { return self.types.error; }
            if !as_callee && let Some(exp) = exp_in && let Ty::Enum(eid) = *self.types.get(exp)
                && self.types.enums[eid.0 as usize].variant_index(name).is_some()
            {
                let en = &self.types.enums[eid.0 as usize].name;
                self.diags.error("E108", span, format!(
                    "enum variant '{name}' requires a leading '.' or type prefix: write '.{name}' or '{en}.{name}'"
                ));
                return self.types.error;
            }
            self.suggest_name(ctx, span, name, None, as_callee);
        } else { ctx.note_fn_pointer_miss(id); }
        self.types.error
    }
}
