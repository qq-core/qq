//! Render each check group's diagnostics against its own source map.
use super::{Output, Timings, fix, json_esc, render_compact};
use crate::check::scfg::{cutover::CutoverReport, smoke::Report};
use crate::span::{DiagBag, SourceMap};
use std::collections::{HashMap, VecDeque};
use std::fmt::Write;
use std::path::PathBuf;

pub(super) struct Group<'a> {
    pub files: &'a [PathBuf],
    pub sm: SourceMap,
    pub diags: DiagBag,
    pub ok: bool,
    pub dead: String,
    pub shadow: Option<Report>,
    pub cutover: Option<CutoverReport>,
}

impl<'a> Group<'a> {
    pub(super) fn new(files: &'a [PathBuf], sm: SourceMap, diags: DiagBag, ok: bool) -> Self {
        Self { files, sm, diags, ok, dead: String::new(), shadow: None, cutover: None }
    }
}

pub(super) struct Style<'a> {
    pub json: bool,
    pub machine: bool,
    pub compact: bool,
    pub mixed: bool,
    pub safety_shadow: bool,
    pub safety_cutover: bool,
    pub timings: Option<&'a Timings>,
    pub originals: Option<(&'a [PathBuf], &'a [PathBuf])>,
}

fn append_scfg<'a>(out: &mut String, groups: impl Iterator<Item = &'a Group<'a>>, key: &str,
    style: &Style<'_>, report: impl Fn(&Group<'_>) -> Option<String>,
) {
    if style.mixed {
        let mut originals = HashMap::<_, VecDeque<_>>::new();
        if let Some((resolved, raw)) = style.originals {
            for (path, name) in resolved.iter().zip(raw) {
                originals.entry(path).or_default().push_back(name);
            }
        }
        let _ = write!(out, ",\"{key}\":{{\"projects\":[");
        for (i, group) in groups.enumerate() {
            if i != 0 { out.push(','); }
            out.push_str("{\"files\":[");
            for (j, file) in group.files.iter().enumerate() {
                if j != 0 { out.push(','); }
                let name = originals.get_mut(file).and_then(VecDeque::pop_front).unwrap_or(file);
                let _ = write!(out, "\"{}\"", json_esc(&name.to_string_lossy()));
            }
            out.push_str("],\"report\":");
            out.push_str(report(group).as_deref().unwrap_or("null"));
            out.push('}');
        }
        out.push_str("]}");
    } else if let Some(report) = groups.filter_map(report).next() {
        let _ = write!(out, ",\"{key}\":{report}");
    }
}

pub(super) fn write<'a>(stdout: &mut Output, groups: impl Iterator<Item = &'a Group<'a>> + Clone,
    style: Style<'_>, ok: bool, total_fixed: usize, batch: &fix::Batch,
) {
    let mut shadow = groups.clone().filter_map(|g| g.shadow.as_ref());
    if shadow.clone().next().is_some() {
        let state = if !shadow.all(|r| r.ok) { "failed" }
            else if style.mixed && groups.clone().any(|g| g.shadow.is_none()) { "incomplete" }
            else { "passed" };
        eprintln!("Safety CFG shadow {state}");
    }
    if style.machine {
        if let Some(tm) = style.timings { tm.print_json("check"); }
        let mut out = if style.json { format!("{{\"ok\":{ok}") } else { String::new() };
        if style.json {
            DiagBag::append_json_groups_from(groups.clone().map(|g| (&g.diags, &g.sm)), &mut out);
            if style.safety_shadow {
                append_scfg(&mut out, groups.clone(), "safety_cfg_shadow", &style,
                    |g| g.shadow.as_ref().map(Report::json));
            }
            if style.safety_cutover {
                append_scfg(&mut out, groups.clone(), "safety_cfg_cutover", &style,
                    |g| g.cutover.as_ref().map(CutoverReport::json));
            }
        } else {
            for g in groups.clone() { out.push_str(&g.diags.render_json(&g.sm)); }
        }
        let mut extra = false;
        if total_fixed > 0 {
            out.push(if style.json { ',' } else { '{' });
            let _ = write!(out, "\"fixed\":{total_fixed}");
            if batch.dry_run { let _ = write!(out, ",\"edits\":[{}]", batch.preview); }
            if ok && batch.atomic && batch.validated == total_fixed { out.push_str(",\"validated\":true"); }
            extra = true;
        }
        let dead: String = groups.map(|g| g.dead.as_str()).collect();
        if !dead.is_empty() {
            out.push(if style.json || extra { ',' } else { '{' });
            let _ = write!(out, "\"dead\":\"{}\"", json_esc(dead.trim_end()));
            extra = true;
        }
        if style.json || extra { out.push_str("}\n"); }
        stdout.print(format_args!("{out}"));
    } else {
        if let Some(tm) = style.timings { tm.print("check"); }
        for g in groups.clone().filter(|g| !g.diags.items.is_empty()) {
            if style.compact { stdout.print(format_args!("{}", render_compact(&g.sm, &g.diags))); }
            else { eprint!("{}", g.diags.render_human(&g.sm)); }
        }
        if total_fixed > 0 {
            if batch.dry_run { stdout.print(format_args!("{}", batch.preview)); }
            let verb = if batch.dry_run { "would apply" } else { "applied" };
            eprintln!("qq check --fix: {verb} {total_fixed} fix(es)");
        }
        for g in groups { stdout.print(format_args!("{}", g.dead)); }
    }
}
