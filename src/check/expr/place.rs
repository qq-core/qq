use crate::ast::{Arena, Expr, ExprId, GuardAction, Stmt, StmtId};
use crate::check::collect::Checker;
use crate::check::fx::{FnCtx, ImplicitField, NO_TY};
use crate::check::ExprRes;
use crate::span::Span;
use crate::types::Ty;

impl Checker<'_> {
    // A private sync.Atomic global must never be turned into an ordinary
    // lvalue or pointer through a transparent expression wrapper.  Resolve
    // the small set of wrappers that preserve the place identity here so
    // AddrOf and assignment checks share the same root rule.
    pub(in crate::check) fn is_private_atomic_global_place(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> bool {
        match arena.get_expr(id).0 {
            Expr::Ident(_) => matches!(
                self.expr_res.get(&id),
                Some(ExprRes::Global(gid)) if self.is_std_atomic_global(ctx.module, *gid)
            ),
            Expr::Cast { inner, .. } if self.expr_ty[id.0 as usize] == self.expr_ty[inner.0 as usize]
                || self.types.unwrap_opt(self.expr_ty[id.0 as usize]) == Some(self.expr_ty[inner.0 as usize]) =>
                    self.is_private_atomic_global_place(arena, ctx, *inner),
            Expr::Try(inner) | Expr::Field { base: inner, .. } | Expr::Index { base: inner, .. } =>
                self.is_private_atomic_global_place(arena, ctx, *inner),
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                self.is_private_atomic_global_block(arena, ctx, then_body)
                    || elifs.iter().any(|(_, _, body)| self.is_private_atomic_global_block(arena, ctx, body))
                    || self.is_private_atomic_global_block(arena, ctx, else_body)
            }
            Expr::MatchExpr { arms, .. } =>
                arms.iter().any(|arm| self.is_private_atomic_global_block(arena, ctx, &arm.body)),
            Expr::Trust { body, .. } => self.is_private_atomic_global_block(arena, ctx, body),
            Expr::Catch { inner, arms, .. } => self.is_private_atomic_global_place(arena, ctx, *inner)
                || arms.iter().any(|arm| self.is_private_atomic_global_block(arena, ctx, &arm.body)),
            Expr::Coalesce { lhs, rhs } => self.is_private_atomic_global_place(arena, ctx, *lhs)
                || self.is_private_atomic_global_place(arena, ctx, *rhs),
            _ => false,
        }
    }

    fn is_private_atomic_global_block(&self, arena: &Arena, ctx: &FnCtx, body: &[StmtId]) -> bool {
        let Some(&sid) = body.last() else { return false };
        match arena.get_stmt(sid).0 {
            Stmt::Expr(value) | Stmt::Return(Some(value)) => self.is_private_atomic_global_place(arena, ctx, *value),
            Stmt::Guard { action: GuardAction::Return(Some(value)), .. } =>
                self.is_private_atomic_global_place(arena, ctx, *value),
            Stmt::If { then_body, elifs, else_body, .. } => {
                self.is_private_atomic_global_block(arena, ctx, then_body)
                    || elifs.iter().any(|(_, _, branch)| self.is_private_atomic_global_block(arena, ctx, branch))
                    || self.is_private_atomic_global_block(arena, ctx, else_body)
            }
            Stmt::Match { arms, .. } =>
                arms.iter().any(|arm| self.is_private_atomic_global_block(arena, ctx, &arm.body)),
            Stmt::Trust { body, .. } | Stmt::Defer(body) => self.is_private_atomic_global_block(arena, ctx, body),
            _ => false,
        }
    }

    // Binding immutability and packed layout follow inline storage. Deep const
    // still applies after crossing a pointer or a view into separate storage.
    pub(in crate::check) fn place_qualifiers(&self, arena: &Arena, ctx: &FnCtx, mut id: ExprId) -> (bool, bool) {
        let (mut root, mut inline, mut packed) = (id, true, false);
        let read_only = loop {
            if !self.readonly_places.is_empty() && self.readonly_places.contains(&id) { break true; }
            // A slice's .ptr is read-only. Its pointee follows the pointer type.
            if ctx.read_only.contains(&id) && (id == root || !self.is_ty(id, |t| matches!(t, Ty::Ptr { .. }))) {
                break true;
            }
            let base = match arena.get_expr(id).0 {
                Expr::Cast { inner, .. } if self.expr_ty[id.0 as usize] != NO_TY
                    && self.expr_ty[id.0 as usize] == self.expr_ty[inner.0 as usize] => {
                    if id == root { root = *inner; }
                    id = *inner;
                    continue;
                }
                Expr::Ident(n) => {
                    if let Some(b) = ctx.binding(n) { break inline && b.2.immutable(); }
                    match self.lookup_implicit_field(ctx, n) {
                        Some(ImplicitField::SelfField(s, i)) => {
                            packed |= inline && self.types.structs[s.0 as usize].packed;
                            break inline && self.immutable_capture(s, i);
                        }
                        Some(ImplicitField::WithField(w, s, _)) => {
                            packed |= inline && self.types.structs[s.0 as usize].packed;
                            let binding = &ctx.withs[w];
                            break match self.types.get(binding.ty) {
                                Ty::Ptr { is_const, .. } => *is_const,
                                _ => inline && binding.immutable,
                            };
                        }
                        None => break false,
                    }
                }
                Expr::Field { base, .. } => {
                    let bt = self.expr_ty[base.0 as usize];
                    if inline && bt != NO_TY && let Some((s, _)) = self.types.struct_id_of(bt) {
                        packed |= self.types.structs[s.0 as usize].packed;
                    }
                    inline &= self.is_ty(*base, |t| matches!(t, Ty::Struct(_)));
                    *base
                }
                Expr::Index { base, .. } => {
                    if self.is_ty(*base, |t| matches!(t, Ty::Slice { is_const: true, .. } | Ty::Str)) { break true; }
                    inline &= self.is_ty(*base, |t| matches!(t, Ty::Array { .. }));
                    *base
                }
                Expr::Deref(b) => { inline = false; *b }
                _ => break false,
            };
            if self.is_ty(base, |t| matches!(t, Ty::Ptr { is_const: true, .. })) { break true; }
            id = base;
        };
        (read_only, packed)
    }

    pub(in crate::check) fn is_assignable_place(&self, arena: &Arena, id: ExprId) -> bool {
        let ty = self.expr_ty[id.0 as usize];
        if ty == NO_TY || ty == self.types.error { return true; }
        match arena.get_expr(id).0 {
            Expr::Ident(_) => matches!(
                self.expr_res.get(&id),
                Some(ExprRes::Local(_) | ExprRes::Capture(..) | ExprRes::Global(_)
                    | ExprRes::SelfField(..) | ExprRes::WithField(..))
            ),
            Expr::Deref(_) => true,
            Expr::Field { base, .. } => match self.expr_res.get(&id) {
                Some(ExprRes::Global(_)) => true,
                Some(ExprRes::FieldAccess(..)) => self.is_ty(*base, |t| matches!(t, Ty::Ptr { .. }))
                    || self.is_assignable_place(arena, *base),
                _ => false,
            },
            Expr::Index { base, checked: false, .. } => {
                let bt = self.expr_ty[base.0 as usize];
                bt == NO_TY || bt == self.types.error
                    || matches!(self.types.get(bt), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes | Ty::Str)
                    || self.is_assignable_place(arena, *base)
            }
            _ => false,
        }
    }

    pub(in crate::check) fn is_const_lvalue(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> bool {
        self.place_qualifiers(arena, ctx, id).0
    }

    pub(in crate::check) fn check_packed_recv(&mut self, arena: &Arena, ctx: &FnCtx, recv: ExprId, span: Span) {
        if !ctx.report { return; }
        let rt = self.expr_ty[recv.0 as usize];
        if rt == NO_TY || matches!(self.types.get(rt), Ty::Ptr { .. }) { return; }
        if self.place_qualifiers(arena, ctx, recv).1 && self.types.layout(rt).align > 1 {
            self.diags.error("E116", span, "cannot call method on unaligned packed struct field");
        }
    }
}
