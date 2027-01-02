use super::project;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::{env, fs};

pub(super) fn is_delegated_test_target(t: &str) -> bool {
    matches!(
        t,
        "wasm32" | "wasm" | "web" | "wasm-web"
            | "aarch64" | "aarch64-darwin" | "arm64" | "macho" | "fast"
            | "aarch64-linux" | "arm64-linux" | "x86_64-linux" | "x64-linux"
            | "x86_64-windows" | "x64-windows" | "pe" | "riscv64-linux" | "rv64-linux"
    )
}

fn is_delegated_target(t: &str) -> bool {
    is_delegated_test_target(t)
        || t.starts_with("x86_64-")
        || t.starts_with("x64-")
        || t.starts_with("linux-")
        || matches!(
            t,
            "elf64"
                | "x86_64"
                | "win64"
                | "windows-x64"
                | "wasm32-wasi"
                | "aarch64-macos"
                | "aarch64-raw"
                | "thumbv7em-raw"
                | "raw"
                | "dylib"
                | "so"
                | "dll"
                | "staticlib"
                | "riscv64-raw"
                | "rv64-raw"
                | "riscv32-raw"
                | "rv32-raw"
        )
}

pub(super) fn has_delegated_target(args: &[String]) -> bool {
    let mut flags = args.iter().map(String::as_str);
    while let Some(arg) = flags.next() {
        match arg {
            "--" => break,
            "-o" | "--header" | "--export" | "--stack-limit" | "-L" | "-l" => {
                flags.next();
            }
            "--verify-output" | "--receipt" | "--strict-borrows" | "--interleave"
            | "--profile" | "--strip-traps" | "--mir" | "--emit-header" | "--emit-def" | "--wasm-simd" => return true,
            s if is_codegen_option(s) => return true,
            s if s.starts_with("--receipt=") || s.starts_with("--interleave=")
                || s.starts_with("--emit-header=") || s.starts_with("--emit-def=") => return true,
            _ if target_arg(arg, &mut flags).is_some_and(is_delegated_target) => return true,
            _ => {}
        }
    }
    false
}

pub(super) fn is_codegen_option(s: &str) -> bool {
    s == "--cpu" || s.starts_with("--cpu=")
}

pub(super) fn target_arg<'a>(arg: &'a str, flags: &mut impl Iterator<Item = &'a str>) -> Option<&'a str> {
    match arg {
        "-t" | "--target" => flags.next(),
        _ => arg.strip_prefix("-t=").or_else(|| arg.strip_prefix("--target=")),
    }
}

#[test]
fn delegate_build_options_only_in_option_position() {
    for option in [
        "--profile", "--strip-traps", "--mir", "--emit-header", "--emit-header=out.h",
        "--emit-def", "--emit-def=out.def", "--wasm-simd", "--cpu=host",
    ] {
        assert!(has_delegated_target(&["main.qq".into(), option.into()]), "{option}");
        for operand in ["-o", "--header", "--export", "--stack-limit", "-L", "-l", "-t", "--target", "--"] {
            assert!(!has_delegated_target(&[operand.into(), option.into()]), "{operand} {option}");
        }
    }
}

#[test]
fn delegate_riscv_builds() {
    for t in [
        "riscv64-linux",
        "rv64-linux",
        "riscv64-raw",
        "rv64-raw",
        "riscv32-raw",
        "rv32-raw",
        "dylib",
        "so",
        "dll",
        "staticlib",
        "wasm32-wasi",
    ] {
        assert!(has_delegated_target(&["-t".into(), t.into()]));
        assert!(has_delegated_target(&[format!("--target={t}")]));
        assert!(has_delegated_target(&["--header".into(), "out.h".into(), "-t".into(), t.into()]));
        assert!(!has_delegated_target(&["--".into(), "-t".into(), t.into()]));
    }
    assert!(has_delegated_target(&["--verify-output".into(), "src/main.qq".into()]));
    assert!(has_delegated_target(&["--receipt".into(), "-".into(), "src/main.qq".into()]));
    assert!(has_delegated_target(&["--receipt=out.json".into(), "src/main.qq".into()]));
    assert!(has_delegated_target(&["-t".into(), "interp".into(), "--strict-borrows".into()]));
    assert!(has_delegated_target(&["-t".into(), "interp".into(), "--interleave=4".into()]));
    assert!(!has_delegated_target(&["--".into(), "--verify-output".into()]));
    assert!(!has_delegated_target(&["--".into(), "--interleave=4".into()]));
}

fn selfhost_exe_from(exe: &Path) -> Option<PathBuf> {
    let seed = fs::canonicalize(exe).ok()?;
    let uid = project::exe_owner_uid(&seed);
    let dir = seed.parent()?;
    let root = project::trusted_install(dir, uid)
        .map(|(root, _)| root)
        // A standalone seed can also sit at the root of a checkout.
        .or_else(|| project::trusted_std_under(dir, uid).map(|_| dir))?;
    let bin_dir = root.join("bin");
    if project::trusted_real_dir(&bin_dir, uid) {
        let mut cand = bin_dir.join("qq");
        cand.set_extension(env::consts::EXE_EXTENSION);
        if !project::trusted_real_file(&cand, uid) {
            return None;
        }
        // `root`, `bin_dir`, and `cand` have all been canonicalized or rejected
        // when symlinked above, so a second realpath lookup is redundant.
        if cand != seed && cand.starts_with(root) {
            return Some(cand);
        }
    }
    None
}

// Help flags are options only before -- and outside option values.
pub(super) fn native_help(args: &[String]) -> Option<&str> {
    let (first, rest) = args.split_first()?;
    let topic = first == "help";
    let cmd = if topic { rest.first()? } else { first }.as_str();
    if topic && matches!(cmd, "help" | "-h" | "--help" | "version") {
        return Some(cmd);
    }
    if !matches!(cmd, "init" | "check" | "sigs" | "ir" | "build" | "run" | "test") {
        return None;
    }
    if topic {
        return Some(cmd);
    }
    // The seed reports invalid init arguments as JSON even for help flags.
    if cmd == "init" && rest.iter().any(|arg| arg == "--json") {
        return None;
    }
    let mut flags = rest.iter().map(String::as_str);
    while let Some(arg) = flags.next() {
        match (cmd, arg) {
            (_, "--") => break,
            (_, "-h" | "--help") => return Some(cmd),
            // Leave missing names and invalid sizes to the command's diagnostic renderer.
            ("build" | "run" | "test", "-t" | "--target" | "-L" | "-l")
            | ("build" | "check", "--export")
            | ("test", "--affected" | "--min-coverage" | "--lcov") => {
                flags.next().filter(|s| super::named_arg(s))?;
            }
            ("build" | "run" | "check", "--stack-limit") => {
                flags.next()?.parse::<u64>().ok()?;
            }
            ("build", "-o" | "--header" | "--receipt") | ("test", "-k" | "--filter") => {
                flags.next()?;
            }
            _ => {}
        }
    }
    None
}

pub(super) fn try_delegate_selfhost(args: &[String]) -> Option<i32> {
    let cand = selfhost_exe_from(&env::current_exe().ok()?)?;
    Some(Command::new(&cand).args(args).status().map_or_else(
        |e| {
            eprintln!("qq (stage0 seed): failed to exec {}: {e}", cand.display());
            1
        },
        |st| st.code().unwrap_or(1),
    ))
}

pub(super) fn selfhost_command(cmd: &str) -> bool {
    matches!(cmd,
        "c" | "d" | "m" | "s" | "t" | "v" | "x" | "serve" | "explain" | "find" | "guide" | "ownership" | "get"
        | "add" | "rm" | "sync" | "tidy" | "list" | "pkg-verify" | "pkg-audit" | "cache" | "info" | "vendor"
        | "why" | "doctor" | "bench" | "profile" | "fmt" | "lint" | "doc" | "dap" | "lsp" | "refactor" | "update" | "view"
        | "sym" | "map" | "context" | "verify" | "std" | "refs" | "impact" | "audit" | "safety" | "cost" | "api-check"
    )
}

pub(super) fn delegate_selfhost(args: &[String], stdout: &mut super::Output) -> i32 {
    if let Some(status) = try_delegate_selfhost(args) {
        return status;
    }
    let cmd = match args {
        [help, topic, ..] if help == "help" => {
            if !selfhost_command(topic) {
                eprintln!("qq help: unknown command '{topic}'");
                return 2;
            }
            topic.as_str()
        }
        _ => args.first().map_or("", String::as_str),
    };
    let msg = format!(
        "qq (stage0 seed): '{cmd}' is implemented in pure qq. Run \
                   ./selfhost/bootstrap.sh --install to build bin/qq"
    );
    if matches!(cmd, "test" | "t" | "d") {
        return super::test::usage(&args[1..], stdout, &msg);
    }
    eprintln!("{msg}");
    2
}

#[cfg(test)]
mod selfhost_exe_tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT_ID: AtomicU64 = AtomicU64::new(0);

    fn temp_root(tag: &str) -> PathBuf {
        let n = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        let p = env::temp_dir().join(format!("qq_selfhost_exe_{tag}_{}_{n}", std::process::id()));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn accepts_repo_and_installed_layouts() {
        let root = temp_root("valid");
        fs::create_dir_all(root.join("target/release")).unwrap();
        fs::create_dir_all(root.join("target/debug/deps")).unwrap();
        fs::create_dir_all(root.join("bin")).unwrap();
        fs::create_dir_all(root.join("std")).unwrap();
        fs::write(root.join("std/math.qq"), "").unwrap();
        let qq = root.join("bin/qq").with_extension(env::consts::EXE_EXTENSION);
        let seed_rel = root.join("target/release/qqc").with_extension(env::consts::EXE_EXTENSION);
        let seed_dep = root.join("target/debug/deps/qqc-test").with_extension(env::consts::EXE_EXTENSION);
        fs::write(&qq, "").unwrap();
        fs::write(&seed_rel, "").unwrap();
        fs::write(&seed_dep, "").unwrap();
        let qq_canon = fs::canonicalize(&qq).unwrap();
        assert_eq!(selfhost_exe_from(&seed_rel), Some(qq_canon.clone()));
        assert_eq!(selfhost_exe_from(&seed_dep), Some(qq_canon));

        let inst = root.join("installed");
        fs::create_dir_all(inst.join("bin")).unwrap();
        fs::create_dir_all(inst.join("share/qq/std")).unwrap();
        fs::write(inst.join("share/qq/std/math.qq"), "").unwrap();
        let inst_qq = inst.join("bin/qq").with_extension(env::consts::EXE_EXTENSION);
        let inst_seed = inst.join("bin/qqc").with_extension(env::consts::EXE_EXTENSION);
        fs::write(&inst_seed, "").unwrap();
        assert_eq!(selfhost_exe_from(&inst_seed), None);
        fs::write(&inst_qq, "").unwrap();
        assert_eq!(selfhost_exe_from(&inst_seed), Some(fs::canonicalize(&inst_qq).unwrap()));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn rejects_untrusted_ancestors_and_symlinks() {
        // Keep the full ancestor search inside the fixture, regardless of TMPDIR.
        let outer = temp_root("no_std");
        let root = outer.join("repo");
        fs::create_dir_all(root.join("a/b")).unwrap();
        fs::create_dir_all(root.join("bin")).unwrap();
        let seed = root.join("a/b/qqc").with_extension(env::consts::EXE_EXTENSION);
        let qq = root.join("bin/qq").with_extension(env::consts::EXE_EXTENSION);
        fs::write(&seed, "").unwrap();
        fs::write(&qq, "").unwrap();
        assert_eq!(selfhost_exe_from(&seed), None);

        #[cfg(unix)]
        {
            use std::os::unix::fs::{PermissionsExt, symlink};
            fs::create_dir_all(root.join("std")).unwrap();
            fs::write(root.join("std/math.qq"), "").unwrap();
            assert!(selfhost_exe_from(&seed).is_some());

            // Symlinked bin/qq must be rejected.
            let evil = temp_root("evil_target");
            let evil_bin = evil.join("qq");
            fs::write(&evil_bin, "").unwrap();
            fs::remove_file(&qq).unwrap();
            symlink(&evil_bin, &qq).unwrap();
            assert_eq!(selfhost_exe_from(&seed), None);

            // Symlinked bin/ directory must be rejected.
            fs::remove_file(&qq).unwrap();
            fs::remove_dir(root.join("bin")).unwrap();
            symlink(&evil, root.join("bin")).unwrap();
            assert_eq!(selfhost_exe_from(&seed), None);

            // World-writable bin/ or qq must be rejected.
            fs::remove_file(root.join("bin")).unwrap();
            fs::create_dir(root.join("bin")).unwrap();
            fs::write(&qq, "").unwrap();
            fs::set_permissions(&qq, fs::Permissions::from_mode(0o777)).unwrap();
            assert_eq!(selfhost_exe_from(&seed), None);
            fs::set_permissions(&qq, fs::Permissions::from_mode(0o755)).unwrap();
            fs::set_permissions(root.join("bin"), fs::Permissions::from_mode(0o777)).unwrap();
            assert_eq!(selfhost_exe_from(&seed), None);
            fs::set_permissions(root.join("bin"), fs::Permissions::from_mode(0o755)).unwrap();
            fs::set_permissions(&qq, fs::Permissions::from_mode(0o4755)).unwrap();
            assert_eq!(selfhost_exe_from(&seed), None);
            let _ = fs::remove_dir_all(&evil);
        }
        let _ = fs::remove_dir_all(&outer);
    }
}
