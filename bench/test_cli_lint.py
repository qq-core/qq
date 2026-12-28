#!/usr/bin/env python3
"""Exercise lint on named roots, imported modules and literal-preserving repairs."""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
APP = b"""import helper
main(): helper.touch()
only_test() uint: 4
test "uses helper": _=only_test()
"""
HELPER = b"""struct Handle: n uint, text str
Handle.close(): n=0
unused() uint: 2
touch():
 h=Handle{2,"used"}
 _=Handle{1,"v"}.text
"""


def check_option_delimiter(qq, cwd, settings):
    cwd.mkdir(exist_ok=True)

    def call(*args):
        return subprocess.run([qq, "lint", *args], cwd=cwd, env=settings,
                              capture_output=True, timeout=20)

    def output(result):
        return result.returncode, result.stdout, result.stderr

    literal = cwd / "-draft.qq"
    clean = b"main() uint: 7\n"
    literal.write_bytes(clean)
    plain = call("--json", "./" + literal.name)
    delimited = call("--json", "--", literal.name)
    if output(plain) != output(delimited) or output(delimited) != (0, b'{"ok":true}\n', b""):
        raise AssertionError((plain, delimited))

    literal.write_bytes(b"main() uint: 7  ")
    repaired = call("--fix", "--json", "--", literal.name)
    if (repaired.returncode or repaired.stderr or literal.read_bytes() != clean
            or json.loads(repaired.stdout) != {"ok": True, "fixed": 2}):
        raise AssertionError(repaired)

    (cwd / "--json").write_bytes(b"main(): missing()\n")
    reported = call("--", "--json")
    if reported.returncode != 1 or reported.stderr or not reported.stdout.startswith(b"--json:1:9 E108 "):
        raise AssertionError(reported)
    invalid = call("--unknown", "--", "--json")
    if output(invalid) != (2, b"", b"qq lint: unknown flag --unknown\n"):
        raise AssertionError(invalid)


def check(qq, cwd):
    std = Path(os.environ.get("QQ_STD") or ROOT / "std").resolve()
    settings = dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(std))
    check_option_delimiter(qq, cwd / "option-delimiter", settings)

    def run(*args, code=0, umask=-1):
        result = subprocess.run([qq, "lint", *args], cwd=cwd, env=settings,
                                capture_output=True, timeout=20, umask=umask)
        assert result.returncode == code, result
        if "--json" not in args:
            return result.stdout + result.stderr
        assert not result.stderr, result
        data = json.loads(result.stdout)
        assert data["ok"] is (code == 0), data
        if not code:
            assert not data.get("errors") and not data.get("warnings"), data
        return data

    def warnings(*args):
        data = run("--json", *args, code=1)
        assert not data.get("errors"), data
        return data["warnings"]

    # Raw literal bytes include whitespace before CRLF. The comment ends with a quote.
    raw = cwd / "raw.qq"
    prefix = b'main():\r\n _=r"head  \r\nbody\t\r\n// end"'
    tail = '\r\n _="π//" // r"'.encode()
    dirty = prefix + b" \t" + tail
    raw.write_bytes(dirty)
    layout = warnings(raw.name)
    assert [(w["code"], w["line"]) for w in layout] == [("L002", 4), ("L003", 5)], layout
    # Apply the suggested UTF-8 ranges backwards independently of the repair engine.
    preview = dirty
    for item in reversed(layout):
        edit = item["suggest"]
        lo, hi = edit["p"]
        preview = preview[:lo] + edit["s"].encode() + preview[hi:]
    invalid = run("--fix", "--unknown", "--json", raw.name, code=2)
    assert invalid["errors"][0]["code"] == "E001" and "--unknown" in invalid["errors"][0]["msg"], invalid
    assert raw.read_bytes() == dirty
    # Normalizing a missing parent could silently target an unrelated file.
    invalid = run("--fix", "--json", "missing/../raw.qq", code=2)
    assert invalid["errors"][0]["code"] == "E001" and raw.read_bytes() == dirty
    done = run("--json", "--fix", raw.name, "./" + raw.name)
    clean = prefix + tail + b"\r\n"
    assert done["fixed"] == 2 and raw.read_bytes() == preview == clean
    run("--fix", raw.name)
    assert raw.read_bytes() == clean

    if os.name == "posix":
        folder = cwd / "repair"
        folder.mkdir()
        source = folder / "layout.qq"
        original = b"main() uint: 7  "
        source.write_bytes(original)
        source.chmod(0o751)
        (folder / "link.qq").symlink_to(source.name)
        (cwd / "alias").symlink_to(folder.name, target_is_directory=True)
        for name, message in (("repair/link.qq", "symlinked module rejected"),
                              ("alias/layout.qq", "lint fix aborted")):
            blocked = run("--fix", "--json", name, code=1, umask=0o077)
            assert any(message in d["msg"] for d in blocked["errors"]), blocked
            assert source.read_bytes() == original and stat.S_IMODE(source.stat().st_mode) == 0o751
        done = run("--fix", "--json", "./repair/layout.qq", umask=0o077)
        assert done == {"ok": True, "fixed": 2} and source.read_bytes() == b"main() uint: 7\n"
        mode = stat.S_IMODE(source.stat().st_mode)
        assert mode == 0o751, f"repair changed mode 0751 to {mode:04o} under umask 0077"

    # A raw string inside an interpolation belongs to one outer f-string token.
    nested = b'main() uses alloc:\n _=f"good {r"a  \nb"}"'
    raw.write_bytes(nested + b"  ")
    run("--json", "--fix", raw.name)
    assert raw.read_bytes() == nested + b"\n"

    # An exported generic can be the only caller of a private helper in a library.
    api = cwd / "api.qq"
    (cwd / "dep.qq").write_bytes(b"main(): _=0\nanswer() uint: 2\n")
    api.write_bytes(b"import dep\n_bias(n uint) uint: n+1\nwrap<T>(x T) uint: _bias(dep.answer())\n"
                    b"value() uint: dep.answer()\n_spare() uint: 0\n")
    dead, = warnings(api.name)
    assert (dead["code"], dead["line"]) == ("L001", 5) and "_spare" in dead["msg"], dead

    # Only definite exits cut off references, including an unreachable defer registration.
    flow = cwd / "flow.qq"
    flow.write_text(
        "main() uint:\n"
        " defer touch()\n"
        " pick(true) + choose(false) + keep(false,true)\n"
        "pick(flag bool) uint:\n"
        " if flag:\n"
        "  return value()\n"
        "  after_return()\n"
        " else: return value()\n"
        " defer after_branch()\n"
        "choose(flag bool) uint:\n"
        " match flag:\n"
        "  true: return arm()\n"
        "  false: return 1\n"
        " after_match()\n"
        "keep(outer,inner bool) uint:\n"
        " if outer:\n"
        "  if inner: return 2\n"
        "  return 3\n"
        " fallthrough()\n"
        "touch(): _=0\n"
        "value() uint: 7\n"
        "arm() uint: 5\n"
        "fallthrough() uint: 6\n"
        "after_return(): _=0\n"
        "after_branch(): _=0\n"
        "after_match() uint: 0\n",
        encoding="utf-8",
    )
    dead_paths = warnings(flow.name)
    assert [(w["code"], w["line"]) for w in dead_paths] == [("L001", line) for line in (24, 25, 26)], dead_paths
    names = ("after_return", "after_branch", "after_match")
    assert all(name in row["msg"] for name, row in zip(names, dead_paths)), dead_paths
    flow.unlink()

    (cwd / "qq.toml").write_text('name="cli"\nentry="src/app.qq"\n', encoding="utf-8")
    app, helper = "src/app.qq", "src/helper.qq"
    root, dep = cwd / app, cwd / helper
    root.parent.mkdir()
    root.write_bytes(APP)
    dirty_helper = HELPER.rstrip(b"\n") + b" \t"
    dep.write_bytes(dirty_helper)
    # A test-only caller makes only_test reachable. No imported finding belongs to the entry.
    run("--json")
    run("--fix", "--json", app, "./" + app)
    assert dep.read_bytes() == dirty_helper
    root.write_bytes(APP.rstrip(b"\n"))
    run("--json", "--fix")
    assert root.read_bytes() == APP and dep.read_bytes() == dirty_helper

    # Naming the dependency opts it into diagnostics and repair, including on a dotted path.
    args = (app, "./" + helper)
    before = warnings(*args)
    assert sorted(w["code"] for w in before) == ["E131", "L001", "L002", "L003"], before
    assert all(Path(w["file"]) == Path(helper) for w in before), before
    after = warnings("--fix", *args)
    assert sorted((w["code"], w["line"]) for w in after) == [("E131", 6), ("L001", 3)], after
    assert dep.read_bytes() == HELPER and root.read_bytes() == APP
    text = run(*args, code=1)
    assert b"warning[E131]" in text and b"warning[L001]" in text and b"unused" in text, text

    # Errors in a dependency block the whole edit, even when only the caller is a root.
    caller, broken = APP.rstrip(b"\n") + b" ", b"touch(): _=missing  "
    root.write_bytes(caller)
    dep.write_bytes(broken)
    for files in ((app,), args):
        data = run("--fix", "--json", *files, code=1)
        assert any(d["code"] == "E108" and Path(d["file"]) == Path(helper) for d in data["errors"]), data
        assert root.read_bytes() == caller and dep.read_bytes() == broken


def check_export_roots(qq, cwd, settings, *, jsonl=False):
    cwd.mkdir(exist_ok=True)
    app, other = "app.qq", "other.qq"
    source = cwd / app
    sample = (b"main(): _=0\n"
              b"double(i word) word: _twice(i)\n"
              b"_twice(i word) word: i*2\n"
              b"ping() {}\n"
              b"spare(): _=0\n"
              b"pkg pkg_fn() {}\n"
              b"generic<T>(x T) T: x\n"
              b"maybe() uint!bad: fail bad\n"
              b"struct Pair: a, b uint\n"
              b"Pair.get() uint: a\n"
              b"pair() Pair: Pair{1 2}\n"
              b"sum_pair(p Pair) uint: p.a+p.b\n")
    source.write_bytes(sample)
    (cwd / other).write_text("main(): _=0\ndouble(i word) word: _triple(i)\n"
                             "_triple(i word) word: i*3\nonly_other() {}\n", encoding="utf-8")

    def call(code, *args):
        result = subprocess.run([qq, *args], cwd=cwd, env=settings, capture_output=True, timeout=30)
        assert result.returncode == code, result
        return result

    def report(code, *args):
        result = call(code, *args)
        assert not result.stderr, result
        return json.loads(result.stdout)

    def warnings(*args):
        result = report(1, "lint", "--json", *args)
        assert not result.get("errors"), result
        return {(w["file"], w["msg"].split("'")[1]) for w in result["warnings"] if w["code"] == "L001"}

    def dead(*args, output="--json"):
        result = report(0, "check", "--dead", output, *args)
        return set(result.get("dead", "").split()[1:])

    old = warnings(app)
    assert {(app, n) for n in ("double", "_twice", "ping", "spare")}.issubset(old), old
    flags = ("--export", "double", "--export", "ping")
    removed = {(app, n) for n in ("double", "_twice", "ping")}
    assert warnings(app, *flags) == old - removed
    full = dead(app)
    remaining = full - {"app.double", "app._twice", "app.ping"}
    assert {"app.double", "app._twice", "app.ping", "app.spare"} <= full
    assert dead(*flags, app) == remaining
    assert dead("--library", *flags, app) == remaining
    if jsonl:
        assert dead(*flags, app, output="--jsonl") == remaining

    # An identical name in a later root must stay dead, along with its private callee.
    for first, second, kept, drop in ((app, other, "_twice", "_triple"),
                                      (other, app, "_triple", "_twice")):
        rows = warnings("--export", "double", first, second)
        assert {(second, "double"), (second, drop)} <= rows
        assert not rows.intersection({(first, "double"), (first, kept)}), rows
        rows = dead("--export", "double", first, second)
        outer, inner = Path(first).stem, Path(second).stem
        assert {f"{inner}.double", f"{inner}.{drop}"} <= rows
        assert not rows.intersection({f"{outer}.double", f"{outer}.{kept}"}), rows
        call(0, "build", "-t", "wasm32", "--export", "double", "-o", "app.wasm", first, second)

    # Even a valid whitespace edit must wait until every explicit export resolves.
    dirty = sample.rstrip(b"\n") + b"  "
    source.write_bytes(dirty)
    invalid = (
        (("missing",), "expected a public non-fallible root function"),
        (("only_other",), "expected a public non-fallible root function"),
        (("_twice",), "expected a public non-fallible root function"),
        (("pkg_fn",), "expected a public non-fallible root function"),
        (("generic",), "expected a public non-fallible root function"),
        (("maybe",), "expected a public non-fallible root function"),
        (("Pair.get",), "expected a public non-fallible root function"),
        (("double", "double"), "duplicate name"),
        (("main",), "reserved name"),
        (("pair",), "expected a scalar or void result"),
        (("sum_pair",), "expected scalar parameters"),
    )
    for names, why in invalid:
        exports = [word for name in names for word in ("--export", name)]
        message = f"wasm export {names[-1]}: {why}"
        for cmd in (("lint", "--fix"), ("check", "--dead")):
            row = report(1, *cmd, "--json", *exports, app, other)
            assert row["ok"] is False and not row.get("dead") and not row.get("fixed"), row
            assert [(d["code"], d["msg"]) for d in row["errors"]] == [("E001", message)], row
        build = call(1, "build", "-t", "wasm32", *exports, "-o", "invalid.wasm", app, other)
        assert message.encode() in build.stderr and not (cwd / "invalid.wasm").exists(), build
        assert source.read_bytes() == dirty

    for cmd in (("lint",), ("check", "--dead")):
        for rest in ((), ("",), ("--json",)):
            row = report(2, *cmd, "--json", app, "--export", *rest)
            assert "missing value for --export" in row["errors"][0]["msg"], row
    row = report(2, "check", "--json", "--export", "double", app)
    assert "--export requires --dead" in row["errors"][0]["msg"], row

    cutover_source = cwd / "cutover.qq"
    program = (b"import std/vec\n\nentry() uint uses alloc:\n"
               b" use xs=vec.new<uint>()\n before=xs.as_slice()\n xs.push(1)\n before.len\n")
    cutover_source.write_bytes(program)
    cutover = ("check", "--json", "--safety-cfg-cutover", "--dead")
    row = report(1, *cutover, "--export", "missing", cutover_source.name)
    assert [(d["code"], d["file"], d["line"], d["col"]) for d in row["errors"]] == [
        ("E130", cutover_source.name, 7, 2),
    ], row
    gate = row["safety_cfg_cutover"]
    assert gate["frontend_ok"] and gate["complete"] and gate["fns_checked"] == gate["fns_eligible"] > 0, gate

    original = program.replace(b" uses alloc:", b":", 1)
    cutover_source.write_bytes(original)
    row = report(1, *cutover, "--fix", "--atomic", "--export", "entry", cutover_source.name)
    assert [(d["code"], d["file"], d["line"], d["col"]) for d in row["errors"]] == [
        ("E105", cutover_source.name, 3, 1),
    ], row
    assert not row["safety_cfg_cutover"]["frontend_ok"] and not row.get("fixed"), row
    assert cutover_source.read_bytes() == original

    (cwd / "qq.toml").write_text('name="export_roots"\nentry="app.qq"\n', encoding="utf-8")
    fixed = report(1, "lint", "--fix", "--json", *flags)
    assert fixed["fixed"] == 2 and source.read_bytes() == sample, fixed
    assert dead(*flags) == remaining


def check_stage0_forwarding(qq, qqc, cwd):
    install = cwd / "install"
    ext = ".exe" if os.name == "nt" else ""
    pure = install / "bin" / ("qq" + ext)
    seed = install / "target/release" / ("qqc" + ext)
    for exe, dest in ((qq, pure), (qqc, seed)):
        dest.parent.mkdir(parents=True)
        shutil.copy2(exe, dest)
    std = Path(os.environ.get("QQ_STD") or ROOT / "std").resolve()
    shutil.copytree(std, install / "std", symlinks=True)
    settings = dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(install / "std"))

    project = cwd / "project"
    project.mkdir()
    raw = project / "layout with spaces.qq"
    dirty, clean = b"main() uint: 7  ", b"main() uint: 7\n"

    def run(exe, *args):
        return subprocess.run([exe, *args], cwd=project, env=settings,
                              capture_output=True, timeout=20)

    def compare(code, *args, fixed=False):
        outputs = []
        for exe in (pure, seed):
            raw.write_bytes(dirty)
            result = run(exe, "lint", *args)
            assert result.returncode == code and not result.stderr, result
            assert raw.read_bytes() == (clean if fixed else dirty), result
            outputs.append(result.stdout)
        assert outputs[0] == outputs[1], (args, outputs)
        return outputs[0]

    report = json.loads(compare(1, "--json", raw.name))
    assert [w["code"] for w in report["warnings"]] == ["L002", "L003"], report
    assert {w["file"] for w in report["warnings"]} == {raw.name}, report
    invalid = json.loads(compare(2, "--fix", "--json", "--unknown", raw.name))
    assert invalid["errors"][0]["code"] == "E001", invalid
    repaired = json.loads(compare(0, "--fix", "--json", raw.name, fixed=True))
    assert repaired == {"ok": True, "fixed": 2}, repaired

    for cli, jsonl in ((pure, False), (seed, True)):
        check_option_delimiter(cli, cwd / (cli.stem + "-delimiter"), settings)
        check_export_roots(cli, cwd / (cli.stem + "-exports"), settings, jsonl=jsonl)

    help_text = compare(0, "--help")
    usage = run(seed, "--help")
    lint_usage = b"qq lint [--fix] [--json] [--export Name]... [files...]"
    assert help_text.startswith(b"usage: " + lint_usage), help_text
    assert usage.returncode == 0 and not usage.stderr and lint_usage in usage.stdout, usage

    pure.unlink()
    missing = run(seed, "lint", "--fix", "--json", raw.name)
    assert missing.returncode == 2 and not missing.stdout, missing
    assert b"'lint' is implemented in pure qq" in missing.stderr, missing
    assert raw.read_bytes() == dirty, missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, help="Check Stage 0 forwarding as well")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-lint-") as tmp:
        cwd = Path(tmp)
        qq = args.qq.resolve()
        if args.qqc:
            check_stage0_forwarding(qq, args.qqc.resolve(), cwd / "forwarding")
            print("PASS Stage 0 lint forwarding, repairs and missing Selfhost")
        else:
            std = Path(os.environ.get("QQ_STD") or ROOT / "std").resolve()
            settings = dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(std))
            check_export_roots(qq, cwd / "exports", settings)
        check(qq, cwd)
    print("PASS lint root selection, diagnostics, literal preservation and repair boundaries")
    print("PASS lint and dead code reports follow Wasm export roots")
