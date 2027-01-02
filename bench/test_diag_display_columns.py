#!/usr/bin/env python3
"""Check that terminal columns count Unicode scalars and JSON columns count bytes."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
E132 = (
    'swap(a,b *uint): *a=*b\n'
    'f() { _="é"; x=1; swap(&x,&x) }\n'
)
E130 = """import std/str
f() uses alloc {
 use b = str.buf_from("a")
 _="é"; view=b.as_str()
 _="界"; b.push("b")
 _="🫥"; _=view.len
}
"""
E122 = """mut Saved ?*uint
keep(dst **uint,pad str,x *uint) uses state { *dst=x; Saved=x; _=pad }
f(dst **uint) uses state {
 n=1
 _="é"; keep(dst=dst, pad="界", x=&n)
}
"""
WARN_SOURCE = """import std/vec
make() vec.Vec<str> uses alloc { v=vec.new<str>(); v.push("text"); v }
read() str uses alloc: make()[0]
"""
ALIAS_SITES = ((None, 2, "&x)"), ("binding", 2, "x="), ("origin", 2, "&x,"))
CASES = (
    ("unicode_alias.qq", E132, "E132", ALIAS_SITES),
    ("ascii_alias.qq", E132.replace("é", "e"), "E132", ALIAS_SITES),
    ("bare_cr.qq", 'f() { _="é" }\r', "E006", ((None, 1, "\r"),)),
    ("long_alias.qq", E132.replace("é", "a" * 234 + "🫥" + "é" * 130).replace("\n", "\r\n"),
     "E132", ALIAS_SITES),
    ("global_origin.qq", 'mut lit = _io()\n_io() uint { _="é"; puts("hit"); 1 }\n',
     "E105", ((None, 1, "mut lit"), ("origin", 2, "puts("))),
    ("borrow_notes.qq", E130, "E130",
     ((None, 6, "view.len"), ("mutation", 5, "b.push"), ("binding", 4, "view="))),
    ("retaining_origin.qq", E122, "E122", ((None, 5, "keep(dst"), ("origin", 5, "&n"))),
)
HEADER = re.compile(rb"^([^:]+):(\d+):(\d+): ((?:error\[\w+\]|note): .+)$")


def run(binary: Path, cwd: Path, name: str, *flags: str, status: int = 1) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [binary, "check", "--no-cache", *flags, name],
        cwd=cwd, capture_output=True, env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=20,
    )
    if result.returncode != status:
        raise AssertionError((binary, name, result.returncode, result.stdout, result.stderr))
    return result


def text_headers(result: subprocess.CompletedProcess, name: str) -> list[tuple[int, int, bytes]]:
    return [
        (int(line), int(col), body)
        for row in result.stderr.splitlines()
        if (header := HEADER.fullmatch(row))
        for file, line, col, body in (header.groups(),)
        if file == name.encode()
    ]


def baseline_json(result: subprocess.CompletedProcess) -> dict:
    report = json.loads(result.stdout)
    for group, level in (("errors", "error"), ("warnings", "warning")):
        for diag in report.get(group, []):
            diag.setdefault("level", level)
    return report


def check_case(qq: Path, qqc: Path, wd: Path, baseline: Path | None, case: tuple) -> None:
    name, src, code, sites = case
    (wd / name).write_bytes(src.encode())
    humans = [text_headers(run(exe, wd, name), name) for exe in (qqc, qq)]
    assert humans[0] == humans[1], (name, humans)

    json_runs = [run(exe, wd, name, "--json") for exe in (qqc, qq)]
    assert not any(p.stderr for p in json_runs), (name, json_runs)
    reports = [json.loads(p.stdout) for p in json_runs]
    if baseline:
        old = run(baseline, wd, name, "--json")
        assert (baseline_json(old), old.stderr) == (reports[1], json_runs[1].stderr), name
    assert reports[0] == reports[1], (name, reports)
    diag, = reports[1]["errors"]
    assert (diag["code"], diag["level"]) == (code, "error"), diag
    for key, line, needle in sites:
        text = src.split("\n")[line - 1]
        before = text.index(needle)
        loc = diag if key is None else diag[key]
        assert (loc["file"], loc["line"], loc["col"]) == (name, line, len(text[:before].encode()) + 1), loc
        prefix = b"note: " if key else f"error[{code}]: ".encode()
        assert any((ln, col) == (line, before + 1) and body.startswith(prefix) for ln, col, body in humans[1]), (
            name, key, humans[1],
        )


def check_wide_sites(qq: Path, qqc: Path, wd: Path) -> None:
    # Line 7, column 4098 used to share a diagnostic key with line 6, column 2.
    gap = " " * 4096
    tags = "|".join(f"tag{i}" for i in range(510))
    param = f"f OwnedFn() uint!{tags}) uses alloc: _=f\n"
    cases = (
        ("E020", 7, "\n" * 5 + f"first({param}other({gap}{param}"),
        ("E122", 2, "mut Saved ?*uint\nkeep(p *uint) uses state: Saved=p\n"
         f"f() uses state {{\n n=1\n\n keep(&n)\n{gap} keep(&n)\n}}\n"),
        ("E134", 8, "import std/sync\nstruct Job: topic str\nf() uses alloc sync panic {\n\n\n"
         f" use a=sync.chan<Job>(1)\n{gap} use b=sync.chan<Job>(1)\n _=&a\n _=&b\n}}\n"),
    )
    for code, col, source in cases:
        name = f"wide_{code}.qq"
        (wd / name).write_text(source, encoding="utf-8")
        expected = [(6, col), (7, col + len(gap))]
        for driver in (qqc, qq):
            errors = baseline_json(run(driver, wd, name, "--json"))["errors"]
            sites = [(e["line"], e["col"]) for e in errors if e["code"] == code and e["file"] == name]
            headers = text_headers(run(driver, wd, name), name)
            shown = [(ln, c) for ln, c, text in headers if text.startswith(f"error[{code}]".encode())]
            if len(errors) != 2 or sites != expected or shown != expected:
                raise AssertionError((driver, name, expected, sites, shown))


def check_captured_views(qq: Path, qqc: Path, wd: Path) -> None:
    # Same spelling and mutation. The deferred reads refer to the outer view.
    name = "capture.qq"
    (wd / name).write_text("""import std/str
invoke(f Fn() uses alloc) uses alloc: f()
show(s str): _=s.len
sim() uses alloc:
 use buf=str.buf_from("ab")
 view=buf.as_str()
 invoke(|| {
  defer show(view)
  defer show(view)
  defer show(view)
  view str=buf.as_str()
  buf.push("c")
  _=view.len
  _=view.len
  _=view.len
 })
""")
    uses = [(13, 5), (14, 5), (15, 5), (10, 14), (9, 14), (8, 14)]
    bindings = [(11, 3)] * 3 + [(6, 2)] * 3

    def site(loc):
        return loc.get("line"), loc.get("col")

    def shown(result):
        return [(ln, col) for ln, col, msg in text_headers(result, name) if msg.startswith(b"error[E130]")]

    for binary in (qq, qqc):
        rows = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
        if [(r["code"], site(r), site(r.get("binding", {})), site(r.get("mutation", {}))) for r in rows] != [
            ("E130", use, binding, (12, 3)) for use, binding in zip(uses, bindings)
        ]:
            raise AssertionError((binary, rows))
        compact = run(binary, wd, name, "--compact").stdout
        if re.findall(rb"^ (\d+:\d+) E130 ", compact, re.M) != [f"{ln}:{col}".encode() for ln, col in uses]:
            raise AssertionError((binary, compact))
        human = run(binary, wd, name)
        if shown(human) != uses[:2] + uses[3:5] or human.stderr.count(b"omitted 1 more use after the same change") != 2:
            raise AssertionError((binary, human.stderr))

    # A captured pointer can refresh the view. Keep the read after the next mutation.
    (wd / name).write_text("""import std/str
invoke(f Fn() uses alloc) uses alloc: f()
struct Link: p *str
sim() uses alloc:
 use buf=str.buf_from("x")
 view=buf.as_str()
 link=Link{&view}
 invoke(|| {
  buf.push("a")
  _=view.len
  _=view.len
  *link.p=buf.as_str()
  buf.push("b")
  _=view.len
 })
""")
    for binary in (qq, qqc):
        human = run(binary, wd, name)
        if not {(10, 5), (11, 5), (14, 5)}.issubset(shown(human)):
            raise AssertionError((binary, human.stderr))
    reports = json.loads(run(qq, wd, name, "--json").stdout)["errors"]
    if [(site(row), site(row["mutation"])) for row in reports] != [
        ((10, 5), (9, 3)), ((11, 5), (9, 3)), ((12, 4), (9, 3)), ((14, 5), (13, 3))
    ]:
        raise AssertionError(reports)


def check_cascades(qq, qqc, wd):
    check_captured_views(qq, qqc, wd)
    # Interleave two views of one owner, then invalidate a new borrow of a.
    name = "repeat.qq"
    (wd / name).write_text("""import std/str
repeat() uses alloc:
 use buf=str.buf_from("ab")
 a=buf.as_str()
 b=buf.as_str()
 buf.push("c")
 _=a.len
 _=b.len
 _=a.len
 _=b.len
 _=a.len
 _=b.len
 _=a.len
 a=buf.as_str()
 buf.push("d")
 _=a.len
 _=a.len
 _=a.len
swap(a,b *uint): *a=*b
unrelated() { n=1;swap(&n,&n) }
""")
    for binary in (qq, qqc):
        for flags in ((), ("--safety-cfg-cutover",)):
            report = json.loads(run(binary, wd, name, *flags, "--json").stdout)
            rows = report["errors"]
            views = [r for r in rows if r["code"] == "E130"]
            if [r["line"] for r in views] != [*range(7, 14), 16, 17, 18] or [r["mutation"]["line"] for r in views] != [6] * 7 + [15] * 3:
                raise AssertionError(rows)
            compact = run(binary, wd, name, *flags, "--compact")
            if compact.stdout.count(b" E130 ") != 10:
                raise AssertionError(compact)
            result = run(binary, wd, name, *flags)
            dry = run(binary, wd, name, *flags, "--fix", "--dry-run")
            if dry.stderr != result.stderr:
                raise AssertionError((dry.stderr, result.stderr))
            shown = [(line, body.split(b":")[0]) for line, _, body in text_headers(result, name) if body.startswith(b"error[")]
            if shown != [(line, b"error[E130]") for line in (7, 8, 9, 10, 16, 17)] + [(20, b"error[E132]")]:
                raise AssertionError(shown)
            counts = re.findall(rb"note: omitted (\d+) more (uses?) after the same change", result.stderr)
            if counts != [(b"2", b"uses"), (b"1", b"use"), (b"1", b"use")]:
                raise AssertionError(result.stderr)


def check_deferred_output(qq: Path, qqc: Path, wd: Path) -> None:
    check_cascades(qq, qqc, wd)
    name = "unicode_alias.qq"
    for binary in (qqc, qq):
        human = text_headers(run(binary, wd, name), name)
        assert human == text_headers(run(binary, wd, name, "--fix", "--dry-run"), name)
        compact = run(binary, wd, name, "--compact")
        assert not compact.stderr, compact
        assert compact.stdout.startswith(b"unicode_alias.qq:2:28 E132 "), compact
        if b"(binding at 2:15) (origin at 2:25)" not in compact.stdout:
            raise AssertionError(compact)


def check_fix_previews(qq: Path, qqc: Path, wd: Path) -> None:
    multiline = '_inner(\r\n\t"界"\r\n )'
    cases = (
        ("multiline", ("type Err = bad\n_inner(x str) uint!Err:\n if x.len==0: fail bad\n x.len\n"
                       "_outer() uint!Err:\n return @").replace("\n", "\r\n") + multiline + "\r\n",
         "E112", multiline, multiline + "?"),
        ("index", "read() []uint!bad: fail bad\nf() uint!bad: @read()[0]\n", "E112", "read()", "(read()?)"),
        ("checked_index", "read() []uint!bad: fail bad\nf() ?uint!bad: @read()?[0]\n", "E112", "read()", "read()? "),
        ("insertion", "pub f() uses alloc@:\n print_u(1)\n", "E105", "", " io"),
        ("deletion", "main()@: { missing(); return }\n", "E017", ":", ""),
    )

    def escaped(text):
        return text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")

    def fix_lines(result):
        return [row for row in result.stderr.decode().splitlines() if row.startswith("fix (")]

    for name, marked, code, old, new in cases:
        name += ".qq"
        prefix, suffix = marked.split("@")
        raw = (prefix + suffix).encode()
        (wd / name).write_bytes(raw)
        line, start = prefix.count("\n") + 1, len(prefix.encode())
        edit = {"line": line, "p": [start, start + len(old.encode())], "old": old, "new": new}
        action = f"replace `{escaped(old)}` with" if old else "insert"
        want = f"fix (line {line}, byte {start}): {action} `{escaped(new)}`"
        structured, compact = [], []
        for binary in (qqc, qq):
            report = run(binary, wd, name, "--json")
            assert not report.stderr, (binary, name, report.stderr)
            diag, = json.loads(report.stdout)["errors"]
            assert (diag["code"], diag["fix"]) == (code, edit), (binary, name, diag)
            structured.append(report.stdout)
            for flags in ((), ("--fix", "--dry-run")):
                found = fix_lines(run(binary, wd, name, *flags))
                assert found == [want], (binary, name, flags, found, want)
                assert (wd / name).read_bytes() == raw, (binary, name, flags)
            terse = run(binary, wd, name, "--compact")
            assert not terse.stderr and b"fix (line" not in terse.stdout, (binary, name, terse)
            compact.append(terse.stdout)
        assert structured[0] == structured[1] and compact[0] == compact[1], (name, structured, compact)

    name = "spelling.qq"
    (wd / name).write_text("f(total) uint: totla\n", encoding="utf-8")
    for binary in (qqc, qq):
        diag, = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
        assert diag["suggest"]["s"] == "total" and "fix" not in diag, (binary, diag)
        assert not fix_lines(run(binary, wd, name)), binary


def check_compact_ownership(qq: Path, qqc: Path, wd: Path) -> None:
    def require(value, detail):
        if not value:
            raise AssertionError(detail)

    name = "views.qq"
    body = E130.replace("f()", "view_use()") + E132 + E132.splitlines(True)[1].replace("f()", "again()")
    (wd / name).write_text(body, encoding="utf-8")
    for binary in (qqc, qq):
        for flags in ((), ("--safety-cfg-cutover",)):
            rows = baseline_json(run(binary, wd, name, *flags, "--json"))["errors"]
            require(sorted(r["code"] for r in rows) == ["E130", "E132", "E132"], rows)
            compact = run(binary, wd, name, *flags, "--compact")
            require(not compact.stderr, compact)
            header, *lines = compact.stdout.decode().splitlines()
            require(header == name and len(lines) == len(rows), lines)
            shown = set()
            for line, row in zip(lines, rows):
                prefix = f" {row['line']}:{row['col']} {row['code']} {row['msg']}"
                tip = row["help"]
                require(line.startswith(prefix), line)
                require(line.count("(help: ") == int(tip not in shown), line)
                if tip not in shown:
                    require(f"(help: {tip})" in line, line)
                shown.add(tip)
            require(len(shown) == 2, shown)


def check_warning(qq: Path, qqc: Path, wd: Path, baseline: Path | None) -> None:
    name = "owner_warning.qq"
    (wd / name).write_text(WARN_SOURCE)
    reports = []
    for binary in (qqc, qq, *([baseline] if baseline else [])):
        result = run(binary, wd, name, "--warn-leaks", "--json", status=0)
        assert not result.stderr, result
        report = baseline_json(result) if binary == baseline else json.loads(result.stdout)
        assert report["ok"] and not report.get("errors"), report
        diag, = report["warnings"]
        assert (diag["code"], diag.get("level")) == ("E131", "warning"), diag
        reports.append(report)
    assert all(report == reports[0] for report in reports[1:]), reports


def check_unavailable(qq: Path, wd: Path, baseline: Path | None) -> None:
    (wd / "invalid.qq").write_bytes(b"f() { _=\xff }\n")
    for name in ("invalid.qq", "missing.qq"):
        for flags in ((), ("--json",)):
            result = run(qq, wd, name, *flags)
            if baseline:
                old = run(baseline, wd, name, *flags)
                if flags:
                    assert json.loads(result.stdout) == baseline_json(old) and result.stderr == old.stderr, name
                else:
                    assert (result.stdout, result.stderr) == (old.stdout, old.stderr), name
            if flags:
                diag, = json.loads(result.stdout)["errors"]
                assert (diag["level"], diag["code"], diag["file"], diag["line"], diag["col"]) == (
                    "error", "E001", "<input>", 1, 1,
                ), diag
            else:
                assert result.stderr.startswith(b"<input>:1:1: error[E001]: "), result.stderr


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--baseline-qq", type=Path)
    args = parser.parse_args()
    baseline = args.baseline_qq.resolve() if args.baseline_qq else None
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-diagnostic-columns-") as d:
        wd = Path(d)
        for case in CASES:
            check_case(qq, qqc, wd, baseline, case)
        check_wide_sites(qq, qqc, wd)
        check_deferred_output(qq, qqc, wd)
        check_fix_previews(qq, qqc, wd)
        check_compact_ownership(qq, qqc, wd)
        check_warning(qq, qqc, wd, baseline)
        check_unavailable(qq, wd, baseline)
    print(f"PASS {len(CASES)} paired column fixtures, 3 wide pairs, 5 previews, warnings and 2 unavailable sources")


if __name__ == "__main__":
    main()
