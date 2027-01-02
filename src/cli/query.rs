//! Source queries and transactional edits for the bootstrap CLI.
mod check_report;
mod repair;

use super::imports::LabelPolicy;
use super::project::SdkLookup;
use super::loader::{self, CompileOpts, Timings, compile_mir};
use super::{Output, cache, fix, parse_stack_limit, resolve_or_exit};
use crate::check::{CheckOpts, Checked};
use crate::types::{FnId, Ty};
use crate::span::{DiagBag, SourceMap, json_esc, terminal_esc};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;

// Wasm code generation is delegated to Selfhost. Keep this resolver in parity with wasm_abi.qq.
fn resolve_exports(c: &Checked, names: &[&str]) -> Result<Vec<FnId>, String> {
    let scalar = |ty: &Ty| matches!(ty, Ty::Bool | Ty::Int { .. } | Ty::Float { .. });
    let mut root: HashMap<_, _> = c.fns.iter().filter(|f| {
        f.module == 0 && f.recv.is_none() && f.recv_enum.is_none() && !f.is_mono
            && !f.is_test && !f.fallible && !f.is_private && !f.name.starts_with('_')
    }).map(|f| (f.name.as_str(), Some(f))).collect();
    let mut roots = Vec::with_capacity(names.len());
    for &name in names {
        let error = |reason: &str| format!("wasm export {name}: {reason}");
        if matches!(name, "memory" | "main" | "qq_alloc" | "qq_free" | "qq_last_err") {
            return Err(error("reserved name"));
        }
        let entry = root.get_mut(name).ok_or_else(|| error("expected a public non-fallible root function"))?;
        let f = entry.take().ok_or_else(|| error("duplicate name"))?;
        if f.params.iter().any(|(_, ty, _)| !scalar(c.types.get(*ty))) {
            return Err(error("expected scalar parameters"));
        }
        let ret = c.types.get(f.ret);
        if !matches!(ret, Ty::Void) && !scalar(ret) {
            return Err(error("expected a scalar or void result"));
        }
        roots.push(f.id);
    }
    Ok(roots)
}

// Relabel only the final report. Literal roots and preview targets stay replayable.
fn sdk_labels(sm: &mut SourceMap, literal: &HashSet<PathBuf>) {
    for f in &mut sm.files {
        if let Some(name) = f.sdk_name.take()
            && !f.path.as_ref().is_some_and(|p| literal.contains(p)) { f.name = name; }
    }
}

fn print_json_err(stdout: &mut Output, sm: &SourceMap, diags: &DiagBag) {
    let mut out = String::from(r#"{"ok":false"#);
    diags.append_json_groups(sm, &mut out);
    stdout.print(format_args!("{out}}}\n"));
}

// An invalid flag can precede the output option. Ignore arguments past the separator.
fn query_usage(args: &[String], stdout: &mut Output, msg: &str, allow_jsonl: bool) -> i32 {
    let mut flags = args.iter().take_while(|a| *a != "--");
    let json = flags.clone().any(|a| a == "--json");
    usage(stdout, msg, json, allow_jsonl && !json && flags.any(|a| a == "--jsonl"))
}

pub(super) fn usage(stdout: &mut Output, msg: &str, json: bool, jsonl: bool) -> i32 {
    if json || jsonl {
        let (mut sm, mut diags) = (SourceMap::new(), DiagBag::default());
        loader::input_error(&mut sm, &mut diags, msg);
        if json {
            print_json_err(stdout, &sm, &diags);
        } else {
            stdout.print(format_args!("{}", diags.render_json(&sm)));
        }
    } else {
        eprintln!("{msg}");
    }
    2
}

pub(super) fn cmd_check(args: &[String], stdout: &mut Output) -> i32 {
    let mut usage = |msg: &str| query_usage(args, stdout, msg, true);
    let (mut json, mut jsonl, mut compact, mut dead) = (false, false, false, false);
    let (mut fix, mut show_t, mut warn_leaks, mut freestanding, mut safety_shadow, mut safety_cutover, mut library_mode) = (false, false, false, false, false, false, false);
    let (mut stack_limit, mut files, mut i) = (None, Vec::new(), 0);
    let mut export_names = Vec::new();
    let mut dead_deps = false;
    let mut batch = fix::Batch::default();
    let mut no_cache = false;
    let mut sdk = SdkLookup::Auto;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => json = true,
            "--jsonl" => jsonl = true,
            "--compact" | "-c" => compact = true,
            "--fix" => fix = true,
            "--dry-run" => batch.dry_run = true,
            "--atomic" => batch.atomic = true,
            "--dead" => dead = true,
            "--dead-deps" => {
                dead = true;
                dead_deps = true;
            }
            "--export" => {
                let Some(name) = args.get(i + 1).filter(|s| super::named_arg(s)) else {
                    return usage("qq check: missing value for --export");
                };
                export_names.push(name.as_str());
                i += 1;
            }
            "--warn-leaks" => warn_leaks = true,
            "--freestanding" => freestanding = true,
            "--safety-cfg-shadow" => safety_shadow = true,
            "--safety-cfg-cutover" => safety_cutover = true,
            "--library" => library_mode = true,
            "--stack-limit" => match parse_stack_limit(args, &mut i, "check") {
                Ok(n) => stack_limit = Some(n),
                Err(e) => return usage(&e),
            },
            "--timings" => show_t = true,
            "--no-cache" => no_cache = true,
            "--no-installed-sdk" => sdk = SdkLookup::NoInstalled,
            s if s.starts_with('-') => return usage(&format!("qq check: unknown flag '{s}'")),
            _ => files.push(PathBuf::from(&args[i])),
        }
        i += 1;
    }
    if json && jsonl {
        return usage("qq check: choose either --json or --jsonl");
    }
    if safety_shadow && safety_cutover {
        return usage("qq check: choose either --safety-cfg-shadow or --safety-cfg-cutover");
    }
    if safety_cutover && jsonl {
        return usage("qq check: --safety-cfg-cutover cannot be combined with --jsonl");
    }
    if batch.atomic && (!fix || batch.dry_run) {
        return usage("qq check: --atomic requires --fix without --dry-run");
    }
    batch.dry_run &= fix;
    if !dead && !export_names.is_empty() {
        return usage("qq check: --export requires --dead");
    }
    let originals = (json && (safety_shadow || safety_cutover) && files.len() > 1).then(|| files.clone());
    let mut given = (json || jsonl).then(|| files.iter().cloned().collect::<HashSet<_>>());
    let (files, manifest_src) = match loader::query_inputs(files, fix, sdk) { Ok(f) => f, Err(e) => return usage(&format!("qq check: {e}")) };
    if manifest_src.is_some() && let Some(paths) = &mut given { paths.extend(files.iter().cloned()); }
    let opts = CheckOpts { warn_leaks, freestanding, stack_limit, safety_cfg_cutover: safety_cutover, library_mode };
    let planned = super::project::check_groups(&files);
    let mixed = !planned.is_empty();
    let groups = if mixed { planned.as_slice() } else { std::slice::from_ref(&files) };
    struct Loaded<'a> {
        primary: bool,
        report: check_report::Group<'a>,
        checked: Option<crate::check::Checked>,
    }
    let machine = json || jsonl;
    let keep_checked = dead || safety_shadow || safety_cutover;
    let reuse = !fix && !show_t && !safety_shadow && !safety_cutover && !dead && !cache::disabled(no_cache);
    let (mut total_fixed, mut passes, mut aborted) = (0usize, 0, false);
    let mut tm = Timings::default();
    let (ok, mut single, mut multiple) = loop {
        let can_fix = fix && passes < 8 && !aborted;
        let preview = !fix && (json || (!compact && !jsonl));
        let repair = !dead && (preview || (can_fix && (batch.dry_run || batch.atomic)));
        let mut plan = repair::Plan {
            opts, sdk, shadow: safety_shadow, manifest: manifest_src.as_deref(), left: repair::LIMIT,
        };
        let (mut single, mut multiple) = (None, Vec::new());
        for (index, roots) in groups.iter().enumerate() {
            let mut local = Timings::default();
            // Capture input errors for mixed human output so they stay in package order.
            let labels = LabelPolicy { capture: machine || mixed, terminal_local: !machine };
            let input = loader::load_inputs(roots, sdk, show_t.then_some(&mut local), &batch.edits, labels);
            let key = input.as_ref().ok().filter(|_| reuse).and_then(|i| cache::check_key(i, roots, opts));
            if key.as_ref().is_some_and(cache::Entry::clean) { continue; }
            let result = input.and_then(|i| loader::check_inputs(i, opts, show_t.then_some(&mut local), safety_shadow || repair));
            if show_t {
                tm.lex += local.lex;
                tm.parse += local.parse;
                tm.scan += local.scan;
                tm.check += local.check;
            }
            let (ok, sm, checked, diags) = match result {
                Ok((s, c, d)) => (!d.has_errors(), s, Some(c), d),
                Err((s, d)) => (false, s, None, d),
            };
            if ok && diags.items.is_empty() && let Some(key) = key { key.mark_clean(); }
            if ok && diags.items.is_empty() && !keep_checked && !fix { continue; }
            let mut r = check_report::Group::new(roots, sm, diags, ok);
            if safety_cutover {
                let report = match &checked {
                    Some(c) => crate::check::scfg::cutover::run(c, &r.sm, &mut r.diags),
                    None => crate::check::scfg::cutover::CutoverReport::frontend_failed(0),
                };
                // A successful frontend can leave the first SDK error to cutover.
                if report.frontend_ok { loader::sdk_hint(&r.sm, &mut r.diags); }
                r.ok &= !r.diags.has_errors();
                r.cutover = Some(report);
            }
            if repair && !r.ok && plan.left > 0 && let Some(c) = &checked {
                let start = show_t.then(std::time::Instant::now);
                plan.validate(&mut r, c, &batch);
                if let Some(start) = start { tm.check += start.elapsed(); }
            }
            let loaded = Loaded { primary: index == 0, report: r, checked: if keep_checked { checked } else { None } };
            if mixed { multiple.push(loaded); } else { single = Some(loaded); }
        }
        let loaded = if mixed { multiple.as_mut_slice() } else { single.as_mut_slice() };
        if can_fix {
            // Every group above used the same staged bytes. Apply the next round only now.
            let n: usize = loaded.iter_mut().map(|g| {
                let r = &mut g.report;
                fix::apply_fixes(&mut r.sm, &r.diags, r.files, manifest_src.as_deref(), &mut batch, machine)
            }).sum();
            total_fixed += n;
            if n > 0 && !batch.dry_run { passes += 1; continue; }
        }
        let mut exports = Vec::new();
        if !export_names.is_empty()
            && let Some(g) = loaded.iter_mut().find(|g| g.primary && g.report.ok)
            && let Some(checked) = &g.checked
        {
            match resolve_exports(checked, &export_names) {
                Ok(fids) => exports = fids,
                Err(msg) => {
                    loader::input_error(&mut g.report.sm, &mut g.report.diags, msg);
                    g.report.ok = false;
                }
            }
        }
        if !batch.edits.is_empty() && loaded.iter().any(|g| !g.report.ok) {
            // Report against the actual source after discarding staged byte offsets.
            batch.edits.clear();
            total_fixed = 0;
            aborted = true;
            continue;
        }
        for g in &mut *loaded {
            let r = &mut g.report;
            if safety_shadow && let Some(c) = &g.checked {
                let report = crate::check::scfg::smoke::run(c, &r.sm, r.files);
                r.ok &= report.ok;
                r.shadow = Some(report);
            }
            if r.ok && dead && !aborted && let Some(c) = &g.checked {
                r.dead = c.format_dead(&r.sm, if g.primary { &exports } else { &[] }, dead_deps);
            }
        }
        let mut ok = loaded.iter().all(|g| g.report.ok);
        if mixed && !ok && !batch.edits.is_empty() {
            batch.edits.clear();
            total_fixed = 0;
            aborted = true;
            continue;
        }
        if ok {
            let failed = if aborted { Some(files[0].as_path()) } else { batch.publish().err() };
            if let Some(path) = failed {
                // No staged line or warning belongs in an output failure.
                for g in &mut *loaded {
                    g.report.diags.items.clear();
                    g.report.dead.clear();
                }
                let group = loaded.iter().position(|g| g.report.files.iter().any(|f| f == path)).unwrap_or(0);
                let r = &mut loaded[group].report;
                let file = r.sm.add(path.display().to_string(), None, String::new());
                r.diags.error("E001", crate::span::Span::new(file, 0, 0), "fix aborted: source changed or output failed");
                total_fixed = 0;
                ok = false;
            }
        }
        break (ok, single, multiple);
    };
    if let Some(given) = &given {
        for g in single.iter_mut().chain(&mut multiple) { sdk_labels(&mut g.report.sm, given); }
    }
    let style = check_report::Style {
        json, machine, compact, mixed, safety_shadow, safety_cutover, timings: show_t.then_some(&tm),
        originals: originals.as_deref().map(|raw| (files.as_slice(), raw)),
    };
    let reports = single.iter().chain(&multiple).map(|g| &g.report);
    check_report::write(stdout, reports, style, ok, total_fixed, &batch);
    i32::from(!ok)
}

// Use the same spelling for a root and its imports. Preserve a local
// ./std/ label, and never cancel a parent component across a symlink.
fn signature_labels(sm: &mut SourceMap, json: bool) {
    for file in &mut sm.files {
        let name = &mut file.name;
        if !name.starts_with("./std/") && !name.starts_with("//")
            && (name.starts_with("./") || name.contains("/./") || name.contains("//") || name.contains("/../")) {
            use std::path::{Component, Path};
            let path = Path::new(name);
            let mut clean = PathBuf::new();
            for part in path.components() {
                match part {
                    Component::CurDir => {}
                    Component::ParentDir if clean.file_name().is_some() => { clean.pop(); }
                    _ => clean.push(part),
                }
            }
            if path == clean || fs::canonicalize(path).is_ok_and(|p| fs::canonicalize(&clean).is_ok_and(|q| p == q)) {
                *name = clean.to_string_lossy().replace(std::path::MAIN_SEPARATOR, "/");
            }
        }
        if !json { *name = terminal_esc(name); }
    }
}

pub(super) fn cmd_sigs(args: &[String], stdout: &mut Output) -> i32 {
    let (mut json, mut no_deps, mut no_std) = (false, false, false);
    let mut opts = crate::check::SigsOpts::default();
    let mut timings = None;
    let mut files = Vec::new();
    for a in args {
        match a.as_str() {
            "--json" => json = true,
            "--timings" => timings = Some(Timings::default()),
            "--no-deps" => no_deps = true,
            "--no-std" => no_std = true,
            "--pub" => opts.only_pub = true,
            "--layout" => opts.layout = true,
            "--lines" => opts.lines = true,
            s if s.starts_with('-') => return query_usage(args, stdout, &format!("qq sigs: unknown flag {s}"), false),
            _ => files.push(PathBuf::from(a)),
        }
    }
    let (files, _) = match loader::query_inputs(files, false, SdkLookup::Auto) {
        Ok(f) => f,
        Err(e) => {
            let msg = format!("qq sigs: {e}");
            return query_usage(args, stdout, &msg, false);
        }
    };
    let labels = LabelPolicy { capture: json, terminal_local: opts.lines && !json };
    let input = loader::load_inputs(&files, SdkLookup::Auto, timings.as_mut(), &[], labels);
    match input.and_then(|i| loader::check_inputs(i, CheckOpts::default(), timings.as_mut(), false)) {
        Ok((mut sm, checked, _)) => {
            let emit = timings.as_ref().map(|_| std::time::Instant::now());
            if opts.lines { signature_labels(&mut sm, json); }
            if no_deps || no_std {
                let wants = no_deps.then(|| files.iter().map(|p| fs::canonicalize(p).unwrap_or_else(|_| p.clone())).collect::<HashSet<_>>());
                opts.only_modules = Some(checked.program.modules.iter().enumerate().filter_map(|(i, m)| {
                    let file = sm.get(m.file);
                    if no_std && file.in_sdk { return None; }
                    if let Some(wants) = &wants {
                        let path = file.path.as_ref()?;
                        if !wants.contains(&fs::canonicalize(path).unwrap_or_else(|_| path.clone())) { return None; }
                    }
                    Some(i)
                }).collect());
            }
            stdout.print(format_args!("{}", if json { checked.format_sigs_json_source(&opts, Some(&sm)) } else { checked.format_sigs_opts(&opts, Some(&sm)) }));
            if let Some((mut t, start)) = timings.zip(emit) {
                t.emit = start.elapsed();
                t.print("sigs");
            }
            0
        }
        Err((mut sm, diags)) => {
            if json {
                sdk_labels(&mut sm, &HashSet::new());
                print_json_err(stdout, &sm, &diags);
            } else { eprint!("{}", diags.render_human(&sm)); }
            1
        }
    }
}

pub(super) fn cmd_ir(args: &[String], stdout: &mut Output) -> i32 {
    let (mut opt, mut release, mut unchecked) = (true, false, false);
    let mut files = Vec::new();
    for a in args {
        match a.as_str() {
            "--no-opt" => opt = false,
            "--release" => release = true,
            "--unchecked" => unchecked = true,
            s if s.starts_with('-') => {
                eprintln!("qqc ir: unknown flag '{s}'");
                return 2;
            }
            _ => files.push(PathBuf::from(a)),
        }
    }
    let files = match resolve_or_exit(&files, "qqc ir") {
        Ok(f) => f,
        Err(c) => return c,
    };
    match compile_mir(&files, CompileOpts { release, unchecked, opt, ..Default::default() }, None) {
        Ok((_, mir, _)) => {
            stdout.print(format_args!("{}", mir.dump()));
            0
        }
        Err(c) => c,
    }
}

fn render_compact(sm: &SourceMap, diags: &DiagBag) -> String {
    use std::fmt::Write;
    let mut out = String::new();
    for group in diags.items.chunk_by(|a, b| a.span.file == b.span.file) {
        let sf = sm.get(group[0].span.file);
        let name = terminal_esc(&sf.name);
        let grouped = group.len() > 1;
        if grouped { let _ = writeln!(out, "{name}"); }
        // Bound the extra text per file even on repeated diagnostics.
        let mut shown = [""; 24];
        let mut count = 0;
        for d in group {
            if grouped { out.push(' '); }
            else { let _ = write!(out, "{name}:"); }
            let (l, c) = sf.line_byte_col(d.span.start);
            let _ = write!(out, "{l}:{c} {} {}", d.code, terminal_esc(&d.msg));
            if count < shown.len() && let Some(tip) = d.timeline.as_ref().and_then(|t| t.compact_help(d))
                && !shown[..count].contains(&tip)
            {
                shown[count] = tip;
                count += 1;
                let _ = write!(out, " (help: {tip})");
            }
            let origin = d.origin.as_ref().map(|o| o.span).filter(|_| d.mutation.is_none());
            let mut location = |kind: &str, site: crate::span::Span| {
                let Some(file) = sm.files.get(site.file.0 as usize) else { return false };
                let (line, col) = file.line_byte_col(site.start);
                let _ = write!(out, " ({kind} at ");
                if site.file != d.span.file { let _ = write!(out, "{}:", terminal_esc(&file.name)); }
                let _ = write!(out, "{line}:{col})");
                true
            };
            for (kind, site) in d.related() { location(kind, site); }
            if let Some(site) = origin { location("origin", site); }
            if let Some(t) = &d.timeline {
                // One extra cause at most. A move can already be the mutation or the error.
                for (kind, site) in [("move", t.moved), ("borrow", t.borrow), ("cleanup", t.cleanup), ("conflict", t.conflict)] {
                    let Some(site) = site else { continue };
                    let mut shown = [Some(d.span), d.mutation, d.binding, origin].into_iter().flatten();
                    if shown.any(|s| (s.file, s.start) == (site.file, site.start)) { continue; }
                    if location(kind, site) { break; }
                }
                if t.edit.is_some() && let Some(hint) = &d.hint {
                    let _ = write!(out, " (try `{}`)", terminal_esc(hint));
                }
            }
            out.push('\n');
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::span::Span;

    #[test]
    fn compact_diagnostics_escape_terminal_controls() {
        let mut sm = SourceMap::new();
        let a = sm.add("a\x1b]0;t\x07\u{202e}.qq", None, "x\n".into());
        let b = sm.add("b\n\u{009b}31m.qq", None, "y\n".into());
        let mut diags = DiagBag::default();
        diags.error("E001", Span::new(a, 0, 1), "bad \x1b[31mred\x1b[0m \u{2066}");
        diags.items[0].binding = Some(Span::new(b, 0, 1));
        let out = render_compact(&sm, &diags);
        assert_eq!(out, "a\\x1b]0;t\\x07\\u{202e}.qq:1:1 E001 bad \\x1b[31mred\\x1b[0m \\u{2066} (binding at b\\n\\x9b31m.qq:1:1)\n");
    }

    #[test]
    fn compact_groups_consecutive_diagnostics() {
        let mut sm = SourceMap::new();
        let a = sm.add("a.qq", None, "x\n yz\n".into());
        let b = sm.add("b.qq", None, "z\n".into());
        let mut diags = DiagBag::default();
        diags.error("E108", Span::new(a, 3, 4), "first");
        diags.warn("W001", Span::new(a, 0, 1), "second");
        diags.error("E108", Span::new(b, 0, 1), "third");
        diags.error("E108", Span::new(a, 4, 5), "fourth");
        assert_eq!(render_compact(&sm, &diags), concat!(
            "a.qq\n 2:2 E108 first\n 1:1 W001 second\n",
            "b.qq:1:1 E108 third\na.qq:2:3 E108 fourth\n",
        ));
    }
}
