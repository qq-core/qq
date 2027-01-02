//! Sole-checker `--safety-cfg-cutover` driver and v1 JSON evidence report.
use super::ir::{
    SC_BRANCH, SC_CALL, SC_CHECK_SEND, SC_COPY, SC_EXIT, SC_GUARD, SC_NO, SC_RETURN, SC_TAKE_FIELD, SC_TAKE_PLACE,
    Scfg, ScfgSpan,
};
use super::solve::{
    DIAG_CELL_VIEW, DIAG_FIELD_MOVE, DIAG_NON_SEND, DIAG_PLACE_MOVE, Diag, SolveRes, diag_code, diag_msg, place_key,
};
use super::summary::{build_summaries, direct_call_id, resolved_call};
use super::{Facts, Walker, lower_global};
use crate::ast::{Decl, Expr, ExprId};
use crate::check::{
    Checked, ExprRes, FnSig, fx::FxSet, lambda::send_container_args,
    safety::thread::{cell_generic_elem, is_cell_mod}, safety_expr::call_view, safety_util::is_sync_mod,
};
use crate::span::{DiagBag, FileId, SourceMap, Span, json_esc};
use crate::types::{Ty, TyId};

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct FileCoverage {
    file: String,
    parsed: bool,
    globals_declared: u32,
    globals_checked: u32,
    bodies: u32,
    bodies_empty: u32,
    bodies_checked: u32,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct CutoverReport {
    pub legacy_safety_runs: u32,
    pub frontend_ok: bool,
    pub complete: bool,
    pub summaries_converged: bool,
    pub fns_eligible: u32,
    pub fns_checked: u32,
    pub fns_failed: u32,
    pub fns_unconverged: u32,
    pub globals_eligible: u32,
    pub globals_checked: u32,
    pub globals_failed: u32,
    pub globals_unconverged: u32,
    pub findings_truncated: bool,
    file_coverage: Vec<FileCoverage>,
}

impl CutoverReport {
    pub(crate) fn frontend_failed(legacy_safety_runs: u32) -> Self {
        Self {
            legacy_safety_runs,
            frontend_ok: false,
            complete: legacy_safety_runs == 0,
            summaries_converged: true,
            ..Self::default()
        }
    }

    pub(crate) fn json(&self) -> String {
        use std::fmt::Write;
        let mut out = format!(
            "{{\"version\":1,\"checker\":\"scfg\",\"legacy_safety_runs\":{},\"frontend_ok\":{},\"complete\":{},\"summaries_converged\":{},\"fns_eligible\":{},\"fns_checked\":{},\"fns_failed\":{},\"fns_unconverged\":{},\"globals_eligible\":{},\"globals_checked\":{},\"globals_failed\":{},\"globals_unconverged\":{},\"findings_truncated\":{},\"global_coverage\":[",
            self.legacy_safety_runs,
            self.frontend_ok,
            self.complete,
            self.summaries_converged,
            self.fns_eligible,
            self.fns_checked,
            self.fns_failed,
            self.fns_unconverged,
            self.globals_eligible,
            self.globals_checked,
            self.globals_failed,
            self.globals_unconverged,
            self.findings_truncated,
        );
        for (i, row) in self.file_coverage.iter().filter(|row| row.parsed).enumerate() {
            if i != 0 { out.push(','); }
            let _ = write!(out, "{{\"file\":\"{}\",\"declared\":{},\"checked\":{}}}",
                json_esc(&row.file), row.globals_declared, row.globals_checked);
        }
        out.push_str("],\"function_coverage\":[");
        for (i, row) in self.file_coverage.iter().filter(|row| row.parsed).enumerate() {
            if i != 0 { out.push(','); }
            let _ = write!(out, "{{\"file\":\"{}\",\"declared\":{},\"empty\":{},\"checked\":{}}}",
                json_esc(&row.file), row.bodies, row.bodies_empty, row.bodies_checked);
        }
        out.push_str("]}");
        out
    }

    fn count_declarations(&mut self, c: &Checked, sm: &SourceMap) -> FxSet<(usize, FileId, u32)> {
        self.file_coverage = sm.files.iter().map(|file| FileCoverage {
            file: file.path.as_ref().map_or_else(|| file.name.clone(), |path| path.to_string_lossy().into_owned()),
            ..FileCoverage::default()
        }).collect();
        let mut bodies = FxSet::default();
        for (mi, m) in c.program.modules.iter().enumerate() {
            self.file_coverage[m.file.0 as usize].parsed = true;
            for decl in &m.decls {
                if let Decl::Global { span, .. } = decl {
                    let row = &mut self.file_coverage[span.file.0 as usize];
                    row.parsed = true;
                    row.globals_declared += 1;
                    self.globals_eligible += 1;
                }
                let span = match decl {
                    Decl::Fn(f) if f.type_params.is_empty() && m.receiver_params(f).is_empty() => f.span,
                    Decl::Test { span, .. } => *span,
                    _ => continue,
                };
                let row = &mut self.file_coverage[span.file.0 as usize];
                row.parsed = true;
                row.bodies += 1;
                bodies.insert((mi, span.file, span.start));
            }
        }
        bodies
    }
}

fn to_span(sm: &SourceMap, s: ScfgSpan) -> Option<Span> {
    if s.line == 0 || (s.file as usize) >= sm.files.len() { return None; }
    let end = if s.has_end && s.end > s.start { s.end } else { s.start };
    Some(Span { file: FileId(s.file), start: s.start, end })
}

fn promote_diag(sm: &SourceMap, diags: &mut DiagBag, d: &Diag, fallback: Span, message: Option<String>) {
    let primary = to_span(sm, d.primary);
    let repeated = matches!(d.kind, super::solve::DIAG_ALIAS_MUT | DIAG_FIELD_MOVE)
        && d.primary == d.origin && d.primary == d.invalidation;
    let mutation = if repeated { None } else { to_span(sm, d.invalidation) };
    let binding = if repeated { None } else { to_span(sm, d.origin) };
    let mut message = message.unwrap_or_else(|| if d.iteration_read {
        "iteration uses a view invalidated by owner mutation".into()
    } else { diag_msg(d.kind).into() });
    if d.kind == super::solve::DIAG_VIEW_MUT && !d.iteration_read && d.place >> 56 != u64::from(super::ir::SC_ROOT_GLOBAL)
        && let (Some(read), Some(write), Some(view)) = (primary, mutation, binding)
        && view.file == write.file && write.file == read.file && view.start < write.start && view.start < read.start
    {
        if write.start < read.start {
            message.push_str(". Use the view before the mutation or borrow again afterward if the owner is still live.");
        } else if read.start < write.start {
            message.push_str(". Borrow a fresh view at the point of use if the owner still holds the value you need.");
        }
    }
    diags.error(diag_code(d.kind), primary.unwrap_or(fallback), message);
    if let Some(item) = diags.items.last_mut() {
        item.mutation = mutation;
        item.binding = binding;
    }
}

fn cell_constructor(c: &Checked, f: &FnSig, ty: u32) -> bool {
    let modules = &c.program.modules;
    if f.ret.0 != ty || !f.is_mono || f.recv.is_some() || f.recv_enum.is_some()
        || f.name.split('$').next() != Some("new") || !is_cell_mod(modules, f.module) { return false; }
    let (Ty::Struct(sid), [(_, elem, _)]) = (c.types.get(f.ret), f.params.as_slice()) else { return false; };
    cell_generic_elem(&c.types, modules, *sid, "Cell") == Some(*elem)
}

enum ConstructorSite {
    Template,
    Call(u32),
}

fn cell_site(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<ConstructorSite> {
    if d.kind != DIAG_CELL_VIEW { return None; }
    let (i, check) = cfg.ops.iter().enumerate().find(|(_, op)| op.kind == SC_CHECK_SEND
        && op.subkind == 2 && op.span == d.primary && place_key(cfg, op.src) == d.place)?;
    if cfg.function(c).is_some_and(|f| cell_constructor(c, f, check.aux))
        && (check.origin_expr == SC_NO || matches!(c.program.arena.get_expr(ExprId(check.origin_expr)).0, Expr::StructLit { .. })) {
        return Some(ConstructorSite::Template);
    }
    // The call result check immediately follows its call in the lowered operations.
    let call = &cfg.ops[i.checked_sub(1)?];
    if call.kind != SC_CALL || call.origin_expr != check.origin_expr
        || call.span != check.span || call.dst != check.src { return None; }
    let fid = direct_call_id(c, call.origin_expr)?;
    cell_constructor(c, c.fns.get(fid as usize)?, check.aux).then_some(ConstructorSite::Call(fid))
}

fn chan_constructor(c: &Checked, f: &FnSig, ty: TyId) -> bool {
    let modules = &c.program.modules;
    if f.ret != ty || !f.is_mono || f.recv.is_some() || f.recv_enum.is_some()
        || !is_sync_mod(modules, f.module) || f.name.split('$').next() != Some("chan") { return false; }
    let Some(("Chan", [elem])) = send_container_args(&c.types, modules, ty) else { return false; };
    // Both checks use Send and then local-channel mode on this same element.
    c.thread_substs.get(&f.id).is_some_and(|s| s.len() == 1 && s.values().next() == Some(elem))
}

fn chan_site(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<ConstructorSite> {
    if d.kind != DIAG_NON_SEND { return None; }
    let caller = d.place == 0;
    let mut checks = cfg.ops.iter().enumerate().filter(|(_, op)| op.kind == SC_CHECK_SEND && op.span == d.primary
        && (if caller { op.subkind == 1 } else { op.subkind == 2 && place_key(cfg, op.src) == d.place }));
    let (i, check) = checks.next()?;
    if checks.next().is_some() { return None; }
    let eid = check.origin_expr;
    if caller {
        if eid != check.aux || !check.span.has_end || check.span.end <= check.span.start { return None; }
        let Some(ExprRes::Fn(fid)) = resolved_call(c, eid) else { return None; };
        return chan_constructor(c, c.fns.get(fid.0 as usize)?, c.ty_of(ExprId(eid)))
            .then_some(ConstructorSite::Call(fid.0));
    }
    let f = cfg.function(c)?;
    let ty = TyId(check.aux);
    if !chan_constructor(c, f, ty) { return None; }
    // A declaration check has no expression. Keep it if it could cover a parameter.
    if eid == SC_NO {
        return (check.src == SC_NO && f.params.iter().all(|(_, param, _)| *param != ty))
            .then_some(ConstructorSite::Template);
    }
    // A value check is redundant only if it checks the successful return operand.
    let end = cfg.blocks.get(check.block as usize)?.terminator_op as usize;
    let ret = cfg.ops.get(end)?;
    (end > i && check.src != SC_NO && ret.kind == SC_EXIT && ret.subkind == SC_RETURN
        && ret.flags == 0 && ret.src == check.src).then_some(ConstructorSite::Template)
}

fn optional_owner_message(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<String> {
    if !matches!(d.kind, DIAG_FIELD_MOVE | DIAG_PLACE_MOVE) { return None; }
    let mut ops = cfg.ops.iter();
    let read = ops.find(|o| o.kind == SC_COPY && matches!(o.flags, SC_TAKE_FIELD | SC_TAKE_PLACE)
        && o.span == d.primary && place_key(cfg, o.src) == d.place)?;
    // A plain move of an optional has no guard consuming the projected value.
    if !ops.take_while(|o| o.block == read.block).any(|o| o.kind == SC_EXIT && o.subkind == SC_BRANCH
        && o.flags == SC_GUARD && o.src == read.dst && o.aux == read.origin_expr) { return None; }
    let id = ExprId(read.origin_expr);
    super::super::implicit::optional_owner_hint(&c.program.arena, id, |id| c.expr_res.get(&id),
        &c.types, &c.program.modules, c.ty_of(id)).map(str::to_owned)
}

#[derive(Default)]
struct Findings {
    arrays: Vec<(ExprId, ExprId)>,
    reported: FxSet<u32>,
    pending: Vec<(Diag, Span)>,
}

impl Findings {
    fn promote(&mut self, (c, facts): (&Checked, &Facts), sm: &SourceMap, diags: &mut DiagBag,
        cfg: &Scfg, solved: &SolveRes, fallback: Span) {
        for d in &solved.diags {
            if !self.arrays.is_empty() && let Some(pair) = d.implicit_owner(cfg, d.primary) {
                self.arrays.retain(|row| *row != pair);
            }
            let site = cell_site(c, cfg, d).or_else(|| chan_site(c, cfg, d));
            if matches!(site, Some(ConstructorSite::Template)) {
                self.pending.push((d.clone(), fallback));
                continue;
            }
            let message = optional_owner_message(c, cfg, d)
                .or_else(|| super::solve::owner_message(c, facts, cfg, d, &solved.diags));
            promote_diag(sm, diags, d, fallback, message);
            super::solve::diag_timeline::record(c, sm, cfg, d, diags.items.last_mut().unwrap());
            if let Some(ConstructorSite::Call(fid)) = site && solved.converged && to_span(sm, d.primary).is_some() {
                self.reported.insert(fid);
            }
        }
    }

    fn finish(self, c: &Checked, sm: &SourceMap, diags: &mut DiagBag) {
        for (_, owner) in self.arrays { call_view::report(c, diags, owner); }
        // Keep the template diagnostic when no checked caller reported this instance.
        for (d, fallback) in self.pending {
            if !self.reported.contains(&d.fn_id) { promote_diag(sm, diags, &d, fallback, None); }
        }
    }
}

pub(crate) fn run(c: &Checked, sm: &SourceMap, diags: &mut DiagBag) -> CutoverReport {
    if diags.has_errors() {
        return CutoverReport::frontend_failed(c.legacy_safety_runs);
    }
    let facts = Facts::new(c);
    let sums = build_summaries(c, sm, &facts);
    let mut inputs = super::solve::Inputs::default();
    let mut findings = Findings::default();
    let mut rep = CutoverReport {
        legacy_safety_runs: c.legacy_safety_runs,
        frontend_ok: true,
        complete: false,
        summaries_converged: sums.converged,
        ..CutoverReport::default()
    };
    if !sums.converged {
        diags.error("E122", Span::default(), "Safety CFG summaries did not converge");
        return rep;
    }
    call_view::verify(c, &sums, diags, Some(&mut findings.arrays));
    for d in super::summary::erased_findings(c, sm, &sums) {
        promote_diag(sm, diags, &d, Span::default(), None);
    }
    let mut bodies = rep.count_declarations(c, sm);
    // Global initializers can seed the captured inputs of a function body.
    for (gi, global) in c.globals.iter().enumerate() {
        let cfg = lower_global(c, sm, &facts, gi, true);
        if cfg.failed {
            rep.globals_failed += 1;
            diags.error("E122", global.span, format!("Safety CFG lowering failed for global '{}'", global.name));
            continue;
        }
        let solved = super::solve::solve_with_inputs(c, &cfg, &sums, &facts, &mut inputs);
        rep.globals_checked += 1;
        rep.file_coverage[global.span.file.0 as usize].globals_checked += 1;
        if !solved.converged {
            rep.globals_unconverged += 1;
            diags.error("E122", global.span, format!("Safety CFG solver did not converge for global '{}'", global.name));
        }
        findings.promote((c, &facts), sm, diags, &cfg, &solved, global.span);
    }
    for (fid, _, _, _, body) in &c.fn_bodies {
        if c.erased_generated.contains(fid) || c.drops.helpers.contains_key(fid) {
            continue;
        }
        let sig = &c.fns[fid.0 as usize];
        let declared = !sig.is_mono && bodies.remove(&(sig.module, sig.span.file, sig.span.start));
        if body.is_empty() && Walker::contract_clauses(c, *fid).is_none() {
            if declared { rep.file_coverage[sig.span.file.0 as usize].bodies_empty += 1; }
            continue;
        }
        rep.fns_eligible += 1;
        let mut cfg = Walker::function(c, sm, &facts, sig, body, Some(&sums), true);
        if cfg.failed {
            rep.fns_failed += 1;
            diags.error("E122", sig.span, format!("Safety CFG lowering failed for '{}'", sig.display_name(&c.types)));
            continue;
        }
        inputs.install(&mut cfg);
        let solved = super::solve::solve_with_inputs(c, &cfg, &sums, &facts, &mut inputs);
        rep.fns_checked += 1;
        if declared { rep.file_coverage[sig.span.file.0 as usize].bodies_checked += 1; }
        if !solved.converged {
            rep.fns_unconverged += 1;
            diags.error("E122", sig.span, format!("Safety CFG solver did not converge for '{}'", sig.display_name(&c.types)));
        }
        findings.promote((c, &facts), sm, diags, &cfg, &solved, sig.span);
    }
    findings.finish(c, sm, diags);
    let coverage_matches = rep.file_coverage.iter().all(|row| row.globals_declared == row.globals_checked);
    if !coverage_matches && rep.globals_failed == 0 {
        diags.error("E122", Span::default(), "Safety CFG global coverage does not match parsed declarations");
    }
    let bodies_match = rep.file_coverage.iter().all(|row| row.bodies == row.bodies_empty + row.bodies_checked);
    if !bodies_match && rep.fns_failed == 0 {
        diags.error("E122", Span::default(), "Safety CFG function coverage does not match parsed declarations");
    }
    rep.complete = coverage_matches
        && bodies_match
        && rep.legacy_safety_runs == 0
        && rep.fns_eligible == rep.fns_checked
        && rep.fns_failed == 0
        && rep.fns_unconverged == 0
        && rep.globals_eligible == rep.globals_checked
        && rep.globals_failed == 0
        && rep.globals_unconverged == 0
        && !rep.findings_truncated;
    rep
}
