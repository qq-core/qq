//! Keep errors in a declared callback separate from failed type argument inference.
use super::collect::Checker;
use super::fx::{FxMap, NO_TY};
use super::*;

// An invalid return or error contract can erase a signature. Keep its inputs
// and arity here too. None means resolution already diagnosed this input.
pub(super) struct Inputs {
    owned: bool,
    child: Option<usize>,
    pub direct: bool,
    rejected_contract: bool,
    pub result: Option<TyId>,
    pub params: Vec<Option<TyId>>,
}

impl Checker<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn parameter_type(
        &mut self, arena: &Arena, mi: usize, te: &TypeExpr, span: Span, subst: Option<&FxMap<String, TyId>>,
        mode: (bool, bool), track: bool,
    ) -> (TyId, Option<usize>) {
        let (report, _) = mode;
        let (params, ret, fallible, err_set) = match te {
            TypeExpr::Opt(inner) => {
                let (it, bad) = self.parameter_type(arena, mi, inner, span, subst, mode, track);
                return (self.checked_opt(it, span, report), bad);
            }
            TypeExpr::FnPtr { params, ret, fallible, err_set }
            | TypeExpr::Closure { params, ret, fallible, err_set, .. } => (params, ret, fallible, err_set),
            _ => return (self.resolve_type_mode(arena, mi, te, span, subst, mode), None),
        };
        let mut ps = Vec::with_capacity(params.len());
        let mut diagnosed = Vec::new();
        for (i, p) in params.iter().enumerate() {
            let before = self.diags.items.len();
            let ty = self.resolve_type_mode(arena, mi, p, span, subst, mode);
            if track && ty == self.types.error
                && self.diags.items[before..].iter().any(|d| d.level == crate::span::Level::Error)
            {
                diagnosed.push(i);
            }
            ps.push(ty);
        }
        // A returned callback gets its own inputs, separate from the outer literal.
        let (rt, child) = ret.as_ref().map_or((self.types.void, None), |r| {
            self.parameter_type(arena, mi, r, span, subst, mode, track)
        });
        let (sig, owned) = if let TypeExpr::Closure { effects, owned, .. } = te {
            let ef = self.parse_effects(effects, span, report);
            (self.types.closure(ps, rt, ef), *owned)
        } else { (self.types.fn_ptr(ps, rt), false) };
        let errors = if let Some(es) = err_set {
            let es = self.resolve_err_set_impl(arena, mi, es, span, subst, (report, report));
            Some(CallableErrors::Closed(es))
        } else { fallible.then_some(CallableErrors::Open) };
        let ty = if (owned || !self.probing_named_types()) && errors.as_ref()
            .is_some_and(|es| es.payload_types().any(|ty| ty == self.types.error))
        {
            self.types.error
        } else if owned {
            self.erased_type(mi, sig, errors, span, report)
        } else if *fallible {
            self.borrowed_type(sig, errors, span, report)
        } else { sig };
        if report && *fallible && ty != self.types.error { self.check_callback_result(ty, rt, span); }
        let direct = ty == self.types.error || !diagnosed.is_empty();
        if track && (direct || child.is_some()) {
            let (Ty::FnPtr { params, .. } | Ty::Closure { params, .. }) = self.types.get(sig) else { unreachable!() };
            let mut params: Vec<_> = params.iter().map(|&ty| (!owned || !self.contains_void(ty)).then_some(ty)).collect();
            for i in diagnosed { params[i] = None; }
            let result = (rt != self.types.error && rt != NO_TY && (!owned || rt != self.types.void)).then_some(rt);
            let rejected_contract = *fallible && ty == self.types.error;
            let list = &mut self.closure_bounds.bad_inputs;
            list.push(Inputs { owned, child, direct, rejected_contract, result, params });
            return (ty, Some(list.len() - 1));
        }
        (ty, None)
    }

    pub(super) fn rejected_callback_contract(&self, id: ExprId) -> bool {
        let bounds = &self.closure_bounds;
        bounds.bad_lambda_inputs.get(&id).is_some_and(|&i| bounds.bad_inputs[i].rejected_contract)
    }

    pub(super) fn bind_callback_inputs(&mut self, arena: &Arena, id: ExprId, slot: (FnId, usize)) {
        if let Some(&index) = self.closure_bounds.bad_callbacks.get(&slot) {
            self.bind_callback_value(arena, id, index);
        }
    }

    // Owned bodies are cloned after registration. Follow the function that actually checks the return.
    pub(super) fn register_callback_result(&mut self, id: ExprId, fid: FnId) {
        let b = &mut self.closure_bounds;
        if !b.bad_lambda_inputs.is_empty() && let Some(&i) = b.bad_lambda_inputs.get(&id)
            && let Some(child) = b.bad_inputs[i].child
        {
            let f = &self.fns[fid.0 as usize];
            // An erased result has no type ID, but still has an exact declared child.
            if (!f.ret_inferred).then_some(f.ret) == b.bad_inputs[i].result {
                b.bad_returns.insert(fid, child);
            }
        }
    }

    pub(super) fn bind_callback_tail(&mut self, arena: &Arena, fid: FnId, body: &[StmtId]) {
        if let Some(&index) = self.closure_bounds.bad_returns.get(&fid) {
            tail(arena, body, &mut |id| self.bind_callback_site(arena, id, index));
        }
    }

    pub(super) fn bind_callback_value(&mut self, arena: &Arena, id: ExprId, index: usize) {
        find_source(arena, id, &mut |site| self.bind_callback_site(arena, site, index));
    }

    fn bind_callback_site(&mut self, arena: &Arena, site: ExprId, index: usize) -> Option<()> {
        match arena.get_expr(site).0 {
            Expr::Lambda { move_captures, .. } if *move_captures == self.closure_bounds.bad_inputs[index].owned => {
                self.closure_bounds.bad_lambda_inputs.insert(site, index);
            }
            // A catch arm takes its type from the inner value. A bare none needs our hint for the fallback.
            Expr::Try(inner) | Expr::Catch { inner, .. } => self.bind_callback_value(arena, *inner, index),
            Expr::Coalesce { lhs, rhs } => {
                let next = if matches!(arena.get_expr(*lhs).0, Expr::None) { rhs } else { lhs };
                self.bind_callback_value(arena, *next, index);
            }
            _ => {}
        }
        None
    }
}

// A callback can come from any branch result, never from an earlier statement
// in the same branch. Effect diagnostics stop at the first matching source.
pub(super) fn find_source<T>(
    arena: &Arena, id: ExprId, visit: &mut impl FnMut(ExprId) -> Option<T>,
) -> Option<T> {
    match arena.get_expr(id).0 {
        Expr::Trust { body, .. } => tail(arena, body, visit),
        Expr::IfExpr { then_body, elifs, else_body, .. } => branches(arena, then_body, elifs, else_body, visit),
        Expr::MatchExpr { arms, .. } => arms.iter().find_map(|a| tail(arena, &a.body, visit)),
        _ => visit(id),
    }
}

fn tail<T>(arena: &Arena, body: &[StmtId], visit: &mut impl FnMut(ExprId) -> Option<T>) -> Option<T> {
    match arena.get_stmt(*body.last()?).0 {
        Stmt::Expr(id) => find_source(arena, *id, visit),
        Stmt::Trust { body, .. } => tail(arena, body, visit),
        Stmt::If { then_body, elifs, else_body, .. } => branches(arena, then_body, elifs, else_body, visit),
        Stmt::Match { arms, .. } => arms.iter().find_map(|a| tail(arena, &a.body, visit)),
        _ => None,
    }
}

fn branches<T>(
    arena: &Arena, first: &[StmtId], elifs: &[(Option<String>, ExprId, Vec<StmtId>)], last: &[StmtId],
    visit: &mut impl FnMut(ExprId) -> Option<T>,
) -> Option<T> {
    tail(arena, first, visit).or_else(|| elifs.iter().find_map(|(_, _, b)| tail(arena, b, visit)))
        .or_else(|| tail(arena, last, visit))
}
