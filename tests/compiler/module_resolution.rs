use crate::common::{TempDir, run_all_backends};
use qq::check::CheckOpts;
use qq::cli::load_and_check_opts_std;
use qq::mir;
use std::path::{Path, PathBuf};
use std::process::Command;

fn repo_std() -> &'static Path {
    Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/std"))
}

fn selfhost_bin() -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("QQ_SELFHOST") {
        let path = PathBuf::from(p);
        if path.is_file() {
            return Some(path);
        }
    }
    let default = Path::new(env!("CARGO_MANIFEST_DIR")).join("bin/qq");
    default.is_file().then_some(default)
}

fn compile_with_std(main: &Path, std_dir: &Path) -> mir::MirProgram {
    let (_, checked, _) = load_and_check_opts_std(&[main.to_path_buf()], CheckOpts::default(), Some(std_dir))
        .unwrap_or_else(|(sm, diags)| panic!("compile {} failed: {}", main.display(), diags.render_json(&sm)));
    let mut prog = mir::lower(&checked, false);
    mir::optimize(&mut prog);
    prog
}

fn assert_cli_parity(tag: &str, main: &Path, std_dir: &Path, want_code: i32) {
    let run = |bin: &Path| {
        Command::new(bin)
            .env("QQ_STD", std_dir)
            .args(["run", "-t", "interp"])
            .arg(main)
            .output()
            .unwrap_or_else(|e| panic!("{tag} spawn {}: {e}", bin.display()))
    };
    let s0 = run(Path::new(env!("CARGO_BIN_EXE_qqc")));
    assert_eq!(
        s0.status.code(),
        Some(want_code),
        "{tag} stage0 status={:?} stdout={} stderr={}",
        s0.status,
        String::from_utf8_lossy(&s0.stdout),
        String::from_utf8_lossy(&s0.stderr),
    );
    if let Some(sh_bin) = selfhost_bin() {
        let sh = run(&sh_bin);
        assert_eq!(
            sh.status.code(),
            s0.status.code(),
            "{tag} selfhost parity mismatch: stage0={:?} selfhost={:?} stderr={}",
            s0.status,
            sh.status,
            String::from_utf8_lossy(&sh.stderr),
        );
        assert_eq!(sh.stdout, s0.stdout, "{tag} selfhost stdout mismatch");
    }
}

#[test]
fn sibling_peer_resolution_is_deterministic_across_import_order() {
    let dir = TempDir::new("sibling_peers");
    dir.write("a/helper.qq", "from_a() uint: 11\n");
    dir.write("a/use_a.qq", "val() uint: helper.from_a()\n");
    dir.write("b/helper.qq", "from_b() uint: 29\n");
    dir.write("b/use_b.qq", "val() uint: helper.from_b()\n");

    let ab = dir.write(
        "main_ab.qq",
        "import a/use_a\nimport b/use_b\nmain() uint: use_a.val() + use_b.val()\n",
    );
    let prog_ab = compile_with_std(&ab, repo_std());
    run_all_backends("sibling_distinct_ab", &prog_ab, 40, None);
    assert_cli_parity("sibling_distinct_ab", &ab, repo_std(), 40);

    let ba = dir.write(
        "main_ba.qq",
        "import b/use_b\nimport a/use_a\nmain() uint: use_b.val() + use_a.val()\n",
    );
    let prog_ba = compile_with_std(&ba, repo_std());
    run_all_backends("sibling_distinct_ba", &prog_ba, 40, None);
    assert_cli_parity("sibling_distinct_ba", &ba, repo_std(), 40);
}

#[test]
fn sibling_peer_resolution_same_symbol_runtime_output() {
    let dir = TempDir::new("sibling_same_sym");
    dir.write("a/helper.qq", "val() uint: 7\n");
    dir.write("a/use_a.qq", "val() uint: helper.val()\n");
    dir.write("b/helper.qq", "val() uint: 19\n");
    dir.write("b/use_b.qq", "val() uint: helper.val()\n");

    // Asymmetric combination proves each module calls its own sibling helper.
    let ab = dir.write(
        "main_ab.qq",
        "import a/use_a\nimport b/use_b\nmain() uint: use_a.val() * 10 + use_b.val()\n",
    );
    let prog_ab = compile_with_std(&ab, repo_std());
    run_all_backends("sibling_same_ab", &prog_ab, 89, None);
    assert_cli_parity("sibling_same_ab", &ab, repo_std(), 89);

    let ba = dir.write(
        "main_ba.qq",
        "import b/use_b\nimport a/use_a\nmain() uint: use_a.val() * 10 + use_b.val()\n",
    );
    let prog_ba = compile_with_std(&ba, repo_std());
    run_all_backends("sibling_same_ba", &prog_ba, 89, None);
    assert_cli_parity("sibling_same_ba", &ba, repo_std(), 89);
}

#[test]
fn fstring_loads_std_str_and_runs_with_local_str_and_buf_shadow() {
    let dir = TempDir::new("fstr_std_str");
    dir.write("str.qq", "tag() uint: 7\n");
    let main = dir.write(
        "main.qq",
        "struct Buf: x uint\nmain() uint uses alloc mem:\n b = Buf{x=5}\n s = f\"n={str.tag()}:{b.x}\"\n assert(s == \"n=7:5\")\n s.len + str.tag() + b.x\n",
    );
    let prog = compile_with_std(&main, repo_std());
    run_all_backends("fstr_local_str_shadow", &prog, 17, None);
    assert_cli_parity("fstr_local_str_shadow", &main, repo_std(), 17);
}

#[test]
fn fstr_alias_and_non_fstr_qualifier_do_not_collide_with_std_str() {
    let dir = TempDir::new("fstr_alias_qualifier");
    dir.write("foo.qq", "struct Tag: x uint\nnum() uint: 42\nmake() Tag: Tag{x=13}\n");

    // Importing a module as FStr must still load std/str for f-strings.
    let with_fstr = dir.write(
        "with_fstr.qq",
        "import foo as FStr\nmain() uint uses alloc mem:\n s = f\"v={FStr.num()}\"\n assert(s == \"v=42\")\n FStr.num()\n",
    );
    let prog_fstr = compile_with_std(&with_fstr, repo_std());
    run_all_backends("fstr_alias_with_fstr", &prog_fstr, 42, None);
    assert_cli_parity("fstr_alias_with_fstr", &with_fstr, repo_std(), 42);

    // Non-f-string uses of FStr must not spuriously load std/str.qq.
    let fake_std = dir.0.join("fake_std");
    dir.write("fake_std/str.qq", "struct Broken: =\n");

    let enum_qual = dir.write(
        "enum_qual.qq",
        "enum FStr: A, B\nmain() uint:\n x = FStr.B\n match x:\n  .A: 1\n  .B: 9\n",
    );
    let prog_enum = compile_with_std(&enum_qual, &fake_std);
    run_all_backends("fstr_enum_no_std_str", &prog_enum, 9, None);
    assert_cli_parity("fstr_enum_no_std_str", &enum_qual, &fake_std, 9);

    let alias_qual = dir.write(
        "alias_qual.qq",
        "import foo as FStr\ntake(t FStr.Tag) uint: t.x\nmain() uint: take(FStr.make())\n",
    );
    let prog_alias = compile_with_std(&alias_qual, &fake_std);
    run_all_backends("fstr_alias_no_std_str", &prog_alias, 13, None);
    assert_cli_parity("fstr_alias_no_std_str", &alias_qual, &fake_std, 13);
}
