use super::*;
use std::collections::VecDeque;

#[derive(Default)]
pub(super) struct LambdaInputs {
    pending: Vec<usize>,
    changed: FxSet<usize>,
}

impl Checker<'_> {
    // Generic specializations have distinct AST IDs. A later hint for the
    // same lambda updates its inputs without creating a second body.
    pub(in crate::check) fn refresh_lambda_inputs(
        &mut self, ctx: &FnCtx, fid: FnId, params: &[TyId], ret: Option<TyId>,
        captures: Option<Vec<super::super::fx::ScopeBinding>>,
    ) {
        if ctx.in_probe || !self.callbacks.probing { return; }
        let fi = fid.0 as usize;
        let f = &mut self.fns[fi];
        let offset = usize::from(captures.is_some());
        let mut changed = false;
        for (param, &ty) in f.params[offset..].iter_mut().zip(params) {
            changed |= param.1 != ty;
            param.1 = ty;
        }
        if let Some(ret) = ret {
            changed |= f.ret_inferred || f.ret != ret;
            (f.ret, f.ret_inferred) = (ret, false);
        }
        if let Some(captures) = captures {
            let prior = self.fn_captures.get_mut(&fid).expect("scoped lambda captures");
            changed |= prior.iter().map(|(n, t, k)| (n, t, k.immutable()))
                .ne(captures.iter().map(|(n, t, k)| (n, t, k.immutable())));
            *prior = captures;
        }
        if changed { self.callbacks.lambda_inputs.pending.push(fi); }
    }

    pub(super) fn next_inference_body(
        &mut self, next: &mut usize, pending: &mut VecDeque<usize>,
    ) -> Option<(usize, bool)> {
        let inputs = &mut self.callbacks.lambda_inputs;
        for fi in inputs.pending.drain(..) {
            if fi >= *next { continue; }
            inputs.changed.insert(fi);
            if !std::mem::replace(&mut self.dirty[fi], true) { pending.push_back(fi); }
        }
        let fi = if *next < self.fn_bodies.len() {
            *next += 1;
            *next - 1
        } else {
            pending.pop_front()?
        };
        Some((fi, inputs.changed.remove(&fi)))
    }
}
