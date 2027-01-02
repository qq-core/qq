mod cache;
mod delegate;
mod fix;
mod imports;
mod init_fs;
mod link_args;
mod loader;
mod peer_refs;
mod pkg_lock;
mod pkg_policy;
mod pkg_tree;
mod project;
mod query;
mod test;
mod test_hooks;

use crate::backend::{Target, c11};
use crate::interp;
use crate::mir::MirProgram;
use crate::span::json_esc;
use crate::types::FnId;
use delegate::{delegate_selfhost, has_delegated_target};
use loader::{CompileOpts, Timings, compile_mir, finish_run, resolve_input_files};
pub use loader::{load_and_check, load_and_check_opts_std};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Instant;
use std::{env, fs};

// Latch the first write failure so diagnostics and cleanup (notably test drivers) still run.
struct Output(io::Result<()>);

impl Output {
    fn write(&mut self, f: impl FnOnce(&mut io::StdoutLock<'_>) -> io::Result<()>) {
        if self.0.is_ok() {
            let mut out = io::stdout().lock();
            self.0 = f(&mut out).and_then(|()| out.flush());
        }
    }

    fn print(&mut self, args: std::fmt::Arguments<'_>) {
        self.write(|out| out.write_fmt(args));
    }
}

pub fn main() -> i32 {
    init_fs::restore_child_disposition();
    let mut stdout = Output(Ok(()));
    let status = dispatch(&mut stdout);
    if let Err(e) = stdout.0
        && e.kind() != io::ErrorKind::BrokenPipe
    {
        eprintln!("qqc: stdout: {e}");
        return status.max(1);
    }
    status
}
fn dispatch(stdout: &mut Output) -> i32 {
    let args: Vec<String> = env::args().skip(1).collect();
    let command = args.first().map_or("-h", String::as_str);
    // Validate before native help reduces the arguments to a single topic.
    if (command == "help" && args.len() > 2) || (matches!(command, "-h" | "--help") && args.len() > 1) {
        eprintln!("usage: qq help [cmd]");
        return 2;
    }
    if let Some(cmd) = delegate::native_help(&args) {
        // The IR dump is seed-only. A standalone seed retains its own usage.
        if cmd != "ir"
            && let Some(status) = delegate::try_delegate_selfhost(&["help".into(), cmd.into()])
        {
            return status;
        }
        print_usage(Some(stdout));
        return 0;
    }
    let api_hint = "Use qq doc --compact <module...>.";
    match command {
        "help" if args.get(1).is_some_and(|topic| topic == "api") => {
            stdout.print(format_args!("{api_hint}\n"));
            0
        }
        "help" if args.len() > 1 => delegate_selfhost(&args, stdout),
        "-h" | "--help" | "help" => {
            print_usage(Some(stdout));
            0
        }
        "api" => {
            eprintln!("qqc: unknown subcommand 'api'. {api_hint}");
            2
        }
        "-V" | "--version" | "version" => {
            if args.len() > 1 && !(args.len() == 2 && matches!(args[1].as_str(), "-h" | "--help")) {
                eprintln!("usage: qq version");
                return 2;
            }
            stdout.print(format_args!(concat!("qq ", env!("CARGO_PKG_VERSION"), "\n")));
            0
        }
        "init" => project::cmd_init(&args[1..], stdout),
        "check" => query::cmd_check(&args[1..], stdout),
        "sigs" => query::cmd_sigs(&args[1..], stdout),
        "ir" => cmd_ir(&args[1..], stdout),
        "build" | "run" if has_delegated_target(&args[1..]) => delegate_selfhost(&args, stdout),
        "build" => cmd_build(&args[1..], stdout),
        "run" => cmd_run(&args[1..]),
        "test" if test::should_delegate(&args[1..]) => delegate_selfhost(&args, stdout),
        "test" => test::cmd_test(&args[1..], stdout),
        cmd if delegate::selfhost_command(cmd) => delegate_selfhost(&args, stdout),
        other => {
            eprintln!("qqc: unknown subcommand '{other}'");
            print_usage(None);
            2
        }
    }
}

fn print_usage(stdout: Option<&mut Output>) {
    let usage = concat!(
        "qq / qqc — qq compiler & package manager (v",
        env!("CARGO_PKG_VERSION"),
        ")\n\n\
         Usage:\n  \
           qq init [--lib] <name> [--json]\n  \
           qq c|d|m|s|t|v|x|serve [...] | qq doctor [--json] | qq bench [...] | qq profile [...] (via bin/qq)\n  \
           qq view [--style python|js|go] [--diff [OLD]] FILE | qq view --flow NAME FILE (via bin/qq)\n  \
           qq update [--check | --version X.Y.Z] [--json] (via bin/qq)\n  \
           qq explain E### [--json] (via bin/qq)\n  \
           qq check [--no-cache] [--no-installed-sdk] [--json|--compact] [--fix [--dry-run|--atomic]] \
           [--dead|--dead-deps [--export Name]...] \
           [--warn-leaks] [--freestanding] [--library] [--stack-limit <bytes>] [--timings] [files...]\n  \
           qq sigs [--pub] [--json] [--no-deps] [--no-std] [--layout] [--lines] [--timings] [files...]\n  \
           qq sym <Name> [--dense] [--json] [files...]\n  \
           qq refs <Name> [--count] [--json] [files...] (via bin/qq)\n  \
           qq impact <Name> [--tests] [--count] [--json] [files...]\n  \
           qq ownership <Name> [--full] [--json] [files...]\n  \
           qq context <Name> [--dense] [--limit N|--all] [-b N|--bytes N|--json] [files...] (via bin/qq)\n  \
           qq find [--all] [--json] <query...> (via bin/qq)\n  \
           qq guide [std] [mod...] (via bin/qq)\n  \
           qq std [mod...] [--all] [--lines] [--json] (via bin/qq)\n  \
           qq audit [--no-deps] [--no-std] [--summary] [--json] [files...] (via bin/qq)\n  \
           qqc test -t interp --shared-image [files...] (allow siblings to share layout and IDs)\n  \
           qq cost [--fn Name] [--json] [files...]\n  \
           qq safety [--json] [--tests] [--require-proved] [--deny-extern] [--max-trust N] [files...] (via bin/qq)\n  \
           qq map [--summary] [--no-edges] [--no-std] [--dead] [--no-verify] [-m MODULE|--module MODULE] \
           [--lines] [--json | --mermaid] [--timings] [files...] (via bin/qq)\n  \
           qq verify [--brief] [--root-only] [--no-tests] [--smt-dir dir] [--json] [--timings] \
           [files...] (via bin/qq)\n  \
           qq verify (--snapshot | --baseline file) [--root-only] [--no-tests] [--json] [files...] (via bin/qq)\n  \
           qq doc [--html] [--deps|--no-deps] [--no-std] [-o file] [files...] (via bin/qq)\n  \
           qq doc --compact [--all] <mod...> | qq doc --all <mod...> (via bin/qq)\n  \
           qq doc (-b N|--bytes N) [--after K] <mod...> (via bin/qq)\n  \
           qq doc --query <terms> [(-b N|--bytes N) [--after K]] [mod...] (via bin/qq)\n  \
           qq doc [--compact] std/<mod>.<symbol> [std/<mod>.<symbol>...] (via bin/qq)\n  \
           qq api-check (--snapshot | --baseline file) [--] [files...] (via bin/qq)\n  \
           qq fmt [--canon|--pretty|--dense] [--check|-w|--write] [files...] (via bin/qq)\n  \
           qq lint [--fix] [--json] [--export Name]... [files...] (via bin/qq)\n  \
           qq refactor rename <file> <byte-offset> <name> [--dry-run|--write] [--json] (via bin/qq)\n  \
           qq refactor extract <file> <start> <end> <name> [--dry-run|--write] [--json] (via bin/qq)\n  \
           qq build [--cpu=ISA|--cpu=host] [--no-installed-sdk] [-g|--debug] [--profile] [--strip-traps] \
           [-t native|aarch64|aarch64-linux|aarch64-raw|x86_64-linux|x86_64-windows|x86_64-raw|riscv64-linux|\
           riscv64-raw|riscv32-raw|thumbv7em-raw|wasm32|wasm32-wasi|web|c11|dylib|so|dll|staticlib] \
           [--emit-header[=out.h]] [--emit-def[=out.def]] [-O0..-O3] [--release] [--wasm-simd] [--unchecked] \
           [--verify-output] [--receipt path|-] [--warn-leaks] [--freestanding] [--stack-limit <bytes>] \
           [--timings] [-o out] [-L dir] [-l lib] [files...]\n  \
           qq build -t wasm32|wasm32-wasi|web [--export Name]... [files...] (via bin/qq)\n  \
           qq build -t thumbv7em-raw --freestanding [files...] (requires Clang and LLD)\n  \
           qq run [--cpu=ISA|--cpu=host] [--no-installed-sdk] [-g|--debug] [--profile] [--strip-traps] \
           [-t aarch64|aarch64-linux|x86_64-linux|riscv64-linux|x86_64-windows|native|wasm32|web|interp] \
           [-O0..-O3] [--release] [--wasm-simd] [--unchecked] [--warn-leaks] [--freestanding] [--stack-limit <bytes>] \
           [--interleave[=N]] [--strict-borrows] [--timings] [-L dir] [-l lib] [files...] [-- args...]\n  \
           qq test [-O0|-O1|-O2|-O3|-Os|-Oz] [-g|--debug] [--timings] \
           [--cpu=ISA|--cpu=host] [--no-cache] [--workspace] [--doc] \
           [-t aarch64|aarch64-linux|x86_64-linux|riscv64-linux|x86_64-windows|native|wasm32|web|interp] \
           [--diff] [--trace] [--interleave[=N]] [--strict-borrows] [--release] [--verify-output] [--wasm-simd] \
           [--coverage [--min-coverage N] [--lcov path]] [--unchecked] [--warn-leaks] [--freestanding] [--json] \
           [--fail-only] [-k|--filter substr] [--allow-empty] [-L dir] [-l lib] [paths...]\n  \
           qq test --affected Name [...] (via bin/qq)\n  \
           --cpu requires a host C compiler target (via bin/qq). Without -t it selects native.\n  \
           qq get|add|rm|sync|tidy|list|pkg-verify|pkg-audit|cache|info|vendor|why [...]\n  \
           qq dap [--adapter auto|lldb|gdb] [--formatters DIR] (via bin/qq)\n  \
           qq help <cmd> | qq lsp | qq version\n\n\
         Local qqc commands and output modes\n  \
           qqc ir [--no-opt] [--release] [--unchecked] [files...]\n  \
           qqc check --jsonl [files...]\n  \
           qqc build -t native|c11 --json [-o out] [files...]\n  \
           qqc test -t native|interp --jsonl [paths...]"
    );
    if let Some(out) = stdout {
        out.print(format_args!("{usage}\n"));
    } else {
        eprintln!("{usage}");
    }
}

struct BuildFlags {
    target: Target,
    sdk: project::SdkLookup<'static>,
    opt: String,
    opt_explicit: bool,
    mir_opt: bool,
    debug: bool,
    release: bool,
    unchecked: bool,
    warn_leaks: bool,
    freestanding: bool,
    stack_limit: Option<u64>,
    timings: bool,
    json: bool,
    out: Option<PathBuf>,
    link_args: Vec<String>,
    _link_stages: Vec<link_args::BundleStage>,
    files: Vec<PathBuf>,
    prog_args: Vec<String>,
}

fn named_arg(value: &str) -> bool {
    !value.is_empty() && !value.starts_with('-')
}

fn parse_stack_limit(args: &[String], i: &mut usize, cmd: &str) -> Result<u64, String> {
    if *i + 1 >= args.len() {
        return Err(format!("qq {cmd}: missing value for --stack-limit"));
    }
    *i += 1;
    args[*i]
        .parse::<u64>()
        .map_err(|_| format!("qq {cmd}: invalid --stack-limit '{}' (expected unsigned bytes)", args[*i]))
}

fn parse_target(args: &[String], i: &mut usize, cmd: &str) -> Result<Target, String> {
    let Some(name) = args.get(*i + 1) else {
        return Err(format!("qqc {cmd}: missing value for {}", args[*i]));
    };
    *i += 1;
    Target::parse(name).ok_or_else(|| format!("qqc {cmd}: unknown target '{name}'"))
}

const OPT_LEVELS: [&str; 6] = ["-O0", "-O1", "-O2", "-O3", "-Os", "-Oz"];
fn parse_build_flags(args: &[String], allow_out: bool, cmd: &str) -> Result<BuildFlags, String> {
    let mut f = BuildFlags {
        target: Target::Native,
        sdk: project::SdkLookup::Auto,
        opt: "2".into(),
        opt_explicit: false,
        mir_opt: true,
        debug: false,
        release: false,
        unchecked: false,
        warn_leaks: false,
        freestanding: false,
        stack_limit: None,
        timings: false,
        json: false,
        out: None,
        link_args: Vec::new(),
        _link_stages: Vec::new(),
        files: Vec::new(),
        prog_args: Vec::new(),
    };
    let mut i = 0;
    while i < args.len() {
        if link_args::parse(args, &mut i, cmd, &mut f.link_args)? {
            i += 1;
            continue;
        }
        match args[i].as_str() {
            "--" => {
                f.prog_args = args[i + 1..].to_vec();
                break;
            }
            "--target" | "-t" => f.target = parse_target(args, &mut i, cmd)?,
            "-o" if allow_out => {
                if i + 1 >= args.len() || args[i + 1].is_empty() {
                    return Err(format!("qqc {cmd}: missing value for -o"));
                }
                i += 1;
                f.out = Some(PathBuf::from(&args[i]));
            }
            "--release" => {
                f.release = true;
                if !f.opt_explicit {
                    f.opt = "3".into();
                }
            }
            "--unchecked" => f.unchecked = true,
            "--warn-leaks" => f.warn_leaks = true,
            "--no-installed-sdk" => f.sdk = project::SdkLookup::NoInstalled,
            "--freestanding" => f.freestanding = true,
            "--stack-limit" => f.stack_limit = Some(parse_stack_limit(args, &mut i, cmd)?),
            "-g" | "--debug" => f.debug = true,
            "--no-opt" => f.mir_opt = false,
            "--timings" => f.timings = true,
            "--json" if cmd == "build" => f.json = true,
            s if OPT_LEVELS.contains(&s) => {
                f.opt = s[2..].to_string();
                f.opt_explicit = true;
            }
            s if s.starts_with('-') => return Err(format!("qqc {cmd}: unknown flag '{s}'")),
            _ => f.files.push(PathBuf::from(&args[i])),
        }
        i += 1;
    }
    Ok(f)
}

pub(super) fn resolve_or_exit(files: &[PathBuf], prefix: &str) -> Result<Vec<PathBuf>, i32> {
    resolve_input_files(files).map_err(|e| {
        eprintln!("{prefix}: {e}");
        2
    })
}

fn load_entry(
    args: &[String],
    allow_out: bool,
    cmd: &str,
    want_tm: bool,
) -> Result<(BuildFlags, Vec<PathBuf>, MirProgram, FnId, Timings), i32> {
    let mut f = parse_build_flags(args, allow_out, cmd).map_err(|e| {
        eprintln!("{e}");
        2
    })?;
    let mut files = std::mem::take(&mut f.files);
    let report = |e: String| {
        eprintln!("qqc {cmd}: {e}");
        2
    };
    let named = cmd == "build" && f.target == Target::Native && f.out.is_none();
    let project = if files.is_empty() {
        let (mf, text) = loader::entry_project().map_err(report)?;
        files.push(mf.entry);
        Some(text)
    } else if named && files.len() == 1 {
        project::explicit_project(&files[0])
    } else {
        None
    };
    if named && let Some(name) = project.as_deref().and_then(pkg_lock::build_name) {
        f.out = Some(project::build_output(name).map_err(report)?);
    }
    let mut tm = Timings::default();
    let co = CompileOpts {
        executable: true,
        output: (cmd == "build").then(|| build_output(&f)),
        sdk: f.sdk,
        test_filter: None,
        release: f.release,
        unchecked: f.unchecked,
        opt: f.mir_opt,
        warn_leaks: f.warn_leaks,
        freestanding: f.freestanding,
        stack_limit: f.stack_limit,
        debug: f.debug && f.target != Target::Interp,
    };
    let (_, mir, packages) = compile_mir(&files, co, (want_tm && (f.timings || f.json)).then_some(&mut tm))?;
    let entry = mir.main_fn.ok_or_else(|| {
        eprintln!("qqc {cmd}: no `main()` function found");
        1
    })?;
    if f.target == Target::Native || (cmd == "run" && f.target == Target::C11) {
        if f.debug { f.link_args.push("-g".into()); }
        link_args::append_manifest(&files[0], &packages, false, &f.opt, f.debug, &mut f.link_args, &mut f._link_stages)
            .map_err(|e| {
                eprintln!("qqc {cmd}: {e}");
                1
            })?;
    }
    if crate::backend::frame_traps() {
        eprintln!("\x1eQQ_FRAME_TRAPS");
    }
    Ok((f, files, mir, entry, tm))
}

fn write_file(path: &Path, data: &[u8], cmd: &str) -> i32 {
    crate::backend::write_output(data, path).map_or_else(
        |e| {
            eprintln!("qqc {cmd}: write {}: {e}", path.display());
            1
        },
        |()| 0,
    )
}

fn cmd_ir(args: &[String], stdout: &mut Output) -> i32 {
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

fn build_output(f: &BuildFlags) -> &Path {
    f.out.as_deref().unwrap_or(match f.target {
        Target::Native | Target::Interp => Path::new("a.out"),
        Target::C11 => Path::new("a.c"),
    })
}

fn cmd_build(args: &[String], stdout: &mut Output) -> i32 {
    let (f, _, mir, entry, mut tm) = match load_entry(args, true, "build", true) {
        Ok(x) => x,
        Err(c) => return c,
    };
    if !f.link_args.is_empty() && f.target != Target::Native {
        eprintln!("qqc build: -L and -l require -t native");
        return 2;
    }
    let out = build_output(&f);
    let te = Instant::now();
    let rc = match f.target {
        Target::C11 => {
            let s = c11::emit_c(&mir, Some(entry), false);
            tm.emit = te.elapsed();
            write_file(out, s.as_bytes(), "build")
        }
        Target::Native => {
            let unit = c11::emit_native(&mir, Some(entry), false);
            tm.emit = te.elapsed();
            let tl = Instant::now();
            let r = unit.compile(out, &f.opt, &f.link_args).map_or_else(
                |e| {
                    eprintln!("qqc build: {e}");
                    1
                },
                |()| 0,
            );
            tm.link = tl.elapsed();
            r
        }
        Target::Interp => {
            eprintln!("qqc build: cannot build for target interp");
            2
        }
    };
    let tname = format!("{:?}", f.target).to_lowercase();
    if f.timings {
        if f.json {
            tm.print_json(&tname);
        } else {
            tm.print(&tname);
        }
    }
    if f.json && rc == 0 {
        let bytes = fs::metadata(out).map_or(0, |m| m.len());
        stdout.print(format_args!(
            "{{\"ok\":true,\"target\":\"{}\",\"out\":\"{}\",\"bytes\":{},\"traps_elided\":{}}}\n",
            json_esc(&tname),
            json_esc(&out.display().to_string()),
            bytes,
            tm.traps_elided
        ));
    }
    rc
}

fn cmd_run(args: &[String]) -> i32 {
    let (f, files, mir, entry, _) = match load_entry(args, false, "run", false) {
        Ok(x) => x,
        Err(c) => return c,
    };
    if !f.link_args.is_empty() && !matches!(f.target, Target::Native | Target::C11) {
        eprintln!("qqc run: -L and -l require native execution");
        return 2;
    }
    let mut full_args = vec![files[0].display().to_string()];
    full_args.extend(f.prog_args.iter().cloned());

    match f.target {
        Target::Interp => {
            let res = interp::run_cli(&mir, entry, &full_args);
            finish_run(&mir, &res, "interp")
        }
        Target::Native | Target::C11 => {
            let unit = c11::emit_native(&mir, Some(entry), false);
            let tmp = match unit.compile_temp(&f.opt, &env::temp_dir(), &f.link_args) {
                Ok(bin) => bin,
                Err(e) => {
                    eprintln!("qqc run: {e}");
                    return 1;
                }
            };
            let st = Command::new(&tmp.path).args(&f.prog_args).status();
            st.map_or(1, |s| s.code().unwrap_or(1))
        }
    }
}
