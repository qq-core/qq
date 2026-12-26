use super::Summary;
use super::super::ir::{SC_NO, ScfgSpan};
use super::super::solve::Diag;
use crate::check::Checked;
use crate::span::{FileId, SourceMap};
use crate::types::FnId;

pub(in crate::check::scfg) const DIAG_ERASED_INVOKE: u8 = 18;
pub(in crate::check::scfg) const DIAG_ERASED_CLEANUP: u8 = 19;

pub(in crate::check::scfg) fn erased_findings<'a>(
    c: &'a Checked, sm: &'a SourceMap, sum: &'a Summary,
) -> impl Iterator<Item = Diag> + 'a {
    selected_erased_findings(c, sm, sum, |_, _| true)
}

// A conversion can be the only use of an environment. Check both concrete methods
// before different environments share a dispatch signature.
pub(in crate::check::scfg) fn selected_erased_findings<'a>(
    c: &'a Checked, sm: &'a SourceMap, sum: &'a Summary,
    selected: impl Fn(Option<FnId>, FileId) -> bool + 'a,
) -> impl Iterator<Item = Diag> + 'a {
    c.erased_bounds.iter().filter(move |b| selected(b.source_fn, b.span.file)).flat_map(move |bound| {
        [(DIAG_ERASED_INVOKE, Some(bound.invoke)), (DIAG_ERASED_CLEANUP, bound.close)]
            .into_iter().filter_map(move |(kind, target)| {
                let fid = target?.0;
                let method = sum.fns[fid as usize];
                if (method.glob_p | method.ret_b | method.ret_a) & 1 == 0 {
                    let stores = &sum.stores[..sum.indexed_stores];
                    let start = stores.partition_point(|e| e.fid < fid);
                    let end = stores.partition_point(|e| e.fid <= fid);
                    // Callback arguments can expose the environment without a store.
                    let forwarded = sum.invoke_args[fid as usize].iter().any(|e| e.exposes_receiver(c, fid));
                    if !forwarded && !stores[start..end].iter().any(|e| e.src_slot == 0 && e.dst_slot != 0) {
                        return None;
                    }
                }
                let (line, col) = sm.get(bound.span.file).line_byte_col(bound.span.start);
                let site = ScfgSpan::from_span(bound.span, line, col);
                Some(Diag { kind, fn_id: SC_NO, primary: site, origin: site, invalidation: site, ..Diag::default() })
            })
    })
}
