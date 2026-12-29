use super::*;
use std::collections::VecDeque;

#[derive(Default)]
pub(super) struct LambdaInputs {
    pending: Vec<usize>,
    changed: FxSet<usize>,
    owned: VecDeque<usize>,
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

    pub(in crate::check) fn recheck_owned_lambda(&mut self, fid: FnId) {
        if self.callbacks.probing { self.callbacks.lambda_inputs.pending.push(fid.0 as usize); }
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
        loop {
            let (fi, delayed) = if *next < self.fn_bodies.len() {
                *next += 1;
                (*next - 1, false)
            } else if let Some(fi) = pending.pop_front() {
                (fi, false)
            } else {
                (self.callbacks.lambda_inputs.owned.pop_front()?, true)
            };
            if let Some((id, s)) = self.owned_inference_shape(fi) {
                // First settle ordinary return-type dependencies. A provisional
                // capture can specialize a generic that takes only its field.
                // A generic argument may need to infer a new invoke before
                // it can select the corresponding shape outside the probe.
                if self.owned_shape_inactive(id, s) && !self.callbacks.pending.contains(&fi) {
                    self.dirty[fi] = false;
                    continue;
                }
                if !delayed {
                    self.callbacks.lambda_inputs.owned.push_back(fi);
                    continue;
                }
            }
            return Some((fi, self.callbacks.lambda_inputs.changed.remove(&fi)));
        }
    }
}
