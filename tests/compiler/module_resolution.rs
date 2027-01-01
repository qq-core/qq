use crate::common::{TempDir, compile_mods_opts, run_all_backends};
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

fn assert_resolution(tag: &str, main: &Path, std_dir: &Path, expected: u8) {
    let mut prog = {
        let (_, checked, _) = load_and_check_opts_std(&[main.to_path_buf()], CheckOpts::default(), Some(std_dir))
            .unwrap_or_else(|(sm, diags)| panic!("compile {} failed: {}", main.display(), diags.render_json(&sm)));
        mir::lower(&checked, false)
    };
    mir::optimize(&mut prog);
    run_all_backends(tag, &prog, u64::from(expected), None);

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
        Some(i32::from(expected)),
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

    let ab = dir.write("main_ab.qq", "import a/use_a\nimport b/use_b\nmain() uint: use_a.val() + use_b.val()\n");
    assert_resolution("sibling_distinct_ab", &ab, repo_std(), 40);

    let ba = dir.write("main_ba.qq", "import b/use_b\nimport a/use_a\nmain() uint: use_b.val() + use_a.val()\n");
    assert_resolution("sibling_distinct_ba", &ba, repo_std(), 40);
}

#[test]
fn sibling_peer_resolution_same_symbol_runtime_output() {
    let dir = TempDir::new("sibling_same_sym");
    dir.write("a/helper.qq", "val() uint: 7\n");
    dir.write("a/use_a.qq", "val() uint: helper.val()\n");
    dir.write("b/helper.qq", "val() uint: 19\n");
    dir.write("b/use_b.qq", "val() uint: helper.val()\n");

    // Asymmetric combination proves each module calls its own sibling helper.
    let ab = dir.write("main_ab.qq", "import a/use_a\nimport b/use_b\nmain() uint: use_a.val() * 10 + use_b.val()\n");
    assert_resolution("sibling_same_ab", &ab, repo_std(), 89);

    let ba = dir.write("main_ba.qq", "import b/use_b\nimport a/use_a\nmain() uint: use_a.val() * 10 + use_b.val()\n");
    assert_resolution("sibling_same_ba", &ba, repo_std(), 89);
}

#[test]
fn fstring_loads_std_str_and_runs_with_local_str_and_buf_shadow() {
    let dir = TempDir::new("fstr_std_str");
    dir.write("str.qq", "tag() uint: 7\n");
    let main = dir.write(
        "main.qq",
        "\
struct Buf: x uint
main() uint uses alloc mem:
 b = Buf{x=5}
 s = f\"n={str.tag()}:{b.x}\"
 assert(s == \"n=7:5\")
 s.len + str.tag() + b.x
",
    );
    assert_resolution("fstr_local_str_shadow", &main, repo_std(), 17);
}

#[test]
fn fstr_alias_and_non_fstr_qualifier_do_not_collide_with_std_str() {
    let dir = TempDir::new("fstr_alias_qualifier");
    dir.write("foo.qq", "struct Tag: x uint\nnum() uint: 42\nmake() Tag: Tag{x=13}\n");

    // Importing a module as FStr must still load std/str for f-strings.
    let with_fstr = dir.write(
        "with_fstr.qq",
        "\
import foo as FStr
main() uint uses alloc mem:
 s = f\"v={FStr.num()}\"
 assert(s == \"v=42\")
 FStr.num()
",
    );
    assert_resolution("fstr_alias_with_fstr", &with_fstr, repo_std(), 42);

    // Non-f-string uses of FStr must not spuriously load std/str.qq.
    let fake_std = dir.0.join("fake_std");
    dir.write("fake_std/str.qq", "struct Broken: =\n");

    let enum_qual =
        dir.write("enum_qual.qq", "enum FStr: A, B\nmain() uint:\n x = FStr.B\n match x:\n  .A: 1\n  .B: 9\n");
    assert_resolution("fstr_enum_no_std_str", &enum_qual, &fake_std, 9);

    let alias_qual =
        dir.write("alias_qual.qq", "import foo as FStr\ntake(t FStr.Tag) uint: t.x\nmain() uint: take(FStr.make())\n");
    assert_resolution("fstr_alias_no_std_str", &alias_qual, &fake_std, 13);
}

fn compile_aliases(modules: &[(&str, &str)]) -> Result<(), String> {
    compile_mods_opts(modules, CheckOpts::default(), false, false).map(drop)
}

#[test]
fn qualified_error_aliases_resolve_through_imports_and_subtraction() {
    let err_mod = "type FeedErr = bad_feed\nhelper() int!FeedErr:\n fail bad_feed\n";
    let main = "\
import err_mod as feed
type Via = feed.FeedErr
type Combined = Via | local_err
from_upstream() int!feed.FeedErr:
 feed.helper()?
from_chain() int!Combined:
 feed.helper()?
local_only() int!Combined - feed.FeedErr:
 fail local_err
";
    compile_aliases(&[("main", main), ("err_mod", err_mod)]).expect("qualified alias fixture failed");
    let excluded = "\
import err_mod as feed
type Combined = feed.FeedErr | local_err
excluded() int!Combined - feed.FeedErr:
 feed.helper()?
";
    let rejected = compile_aliases(&[("err_mod", err_mod), ("main", excluded)])
        .expect_err("qualified subtraction should exclude bad_feed and report E104");
    assert!(rejected.contains("E104"), "wrong diagnostic: {rejected}");
}

#[test]
fn qualified_error_alias_failures_report_at_declaration() {
    let err_mod = "type FeedErr = bad_feed\ntype _Hidden = hidden_err\n";
    let cases = [
        ("unknown module", "bad() int!other.FeedErr:\n 0\n", "E108"),
        ("missing alias", "type Via = feed.NoSuch\n", "E108"),
        ("repeated missing alias", "type Via = feed.NoSuch | feed.NoSuch\n", "E108"),
        ("private alias", "type Via = feed._Hidden\n", "E113"),
        ("bad subtraction", "bad() int!local_err - feed.NoSuch:\n fail local_err\n", "E108"),
        ("qualified alias payload suffix", "bad() int!feed.FeedErr(uint): 0\n", "E010"),
    ];
    for (label, body, code) in cases {
        let main = format!("import err_mod as feed\n{body}");
        let err = compile_aliases(&[("main", &main), ("err_mod", err_mod)]).expect_err(label);
        assert_eq!(err.matches(code).count(), 1, "{label} emitted duplicate or wrong diagnostics: {err}");
    }
}

#[test]
fn cyclic_aliases_report_missing_terms_in_declaration_order() {
    let err_mod = "type FeedErr = bad_feed\n";
    let main = "import err_mod as feed\ntype A = feed.NoA | B\ntype B = feed.NoB | A\n";
    let err = compile_aliases(&[("main", main), ("err_mod", err_mod)])
        .expect_err("cyclic error aliases and missing members should fail");
    assert_eq!(err.matches("E108").count(), 2, "missing alias diagnostics: {err}");
    assert_eq!(err.matches("E117").count(), 2, "cycle diagnostics: {err}");
    assert!(err.find("NoA").unwrap() < err.find("NoB").unwrap(), "missing aliases are out of declaration order: {err}");
}

#[test]
fn ambiguous_imported_error_alias_reports_e118() {
    let left = "type Shared = left_err\n";
    let right = "type Shared = right_err\n";
    let main = "import left.*\nimport right.*\ntype Via = Shared\n";
    let err = compile_aliases(&[("main", main), ("left", left), ("right", right)])
        .expect_err("ambiguous error alias should report E118");
    assert!(err.contains("E118"), "wrong diagnostic: {err}");
}

#[test]
fn generic_qualified_alias_error_is_reported_once() {
    let err_mod = "type FeedErr = bad_feed\n";
    let main = "import err_mod as feed\nbad<T>(x T) int!feed.NoSuch|feed.NoSuch: 0\nmain():\n _=bad(1)\n _=bad(true)\n";
    let err = compile_aliases(&[("main", main), ("err_mod", err_mod)]).expect_err("missing generic alias should fail");
    assert_eq!(err.matches("E108").count(), 1, "duplicate or missing diagnostic: {err}");
}

#[test]
fn generic_method_qualified_alias_error_is_reported_once() {
    let err_mod = "type FeedErr = bad_feed\n";
    let main = "\
import err_mod as feed
struct Box: value int
Box.bad<T>(x T) int!feed.NoSuch: 0
main():
 b=Box{value=0}
 _=b.bad(1)
 _=b.bad(true)
";
    let err =
        compile_aliases(&[("main", main), ("err_mod", err_mod)]).expect_err("missing generic method alias should fail");
    assert_eq!(err.matches("E108").count(), 1, "duplicate or missing diagnostic: {err}");
}
