#!/usr/bin/env python3
"""Check that public imports keep the declaring module through every lookup."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .query_session import session
else:
    from query_session import session

ROOT = Path(__file__).resolve().parents[1]
ITEMS = "Row, Slot, count, choose, N, MARK, Read, read, total"
LEAF = """struct Row: n uint
Row.get() uint: n
struct Slot<T>: v T
N=3
MARK="ok"
mut total uint
count() uint: N
choose<T>(x T) T: x
type Read=missing|stale
read() Row!Read: fail stale
_private() uint: 1
pkg internal() uint: 2
"""
PROGRAM = """import surface as api
import left.*
import right: Row, N, MARK
import leaf
struct Batch: items api.Row[api.N]
DEFAULT=api.N+1
value(x uint=api.N) uint: x
through() Row!api.Read: api.read()?
main() uses panic state:
 b=Batch{}
 assert(b.items.len==N && DEFAULT==4 && value()==3)
 take=api.choose<uint>
 a api.Slot<Row>=api.Slot<Row>{leaf.Row{take(count())}}
 r leaf.Row=through() catch { missing: Row{}; stale: a.v }
 assert(r.get()==3)
 n=match "ok" { api.MARK: api.N; _: 0 }
 api.total=n
 assert(leaf.total==3 && total==3 && api.count()==3)
"""


def write(cwd, module, text):
    (cwd / f"{module}.qq").write_text(text, encoding="utf-8")


def run(exe, cwd, *args, status=0):
    p = subprocess.run([exe, *args, "main.qq"], cwd=cwd, timeout=30, text=True,
                       capture_output=True, env=dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(ROOT / "std")))
    if p.returncode != status:
        raise AssertionError((exe, args, p.returncode, p.stdout, p.stderr))
    return p.stdout


def dotted_import_repairs(compilers, cwd):
    (cwd / "dir/child").mkdir(parents=True)
    write(cwd, "dir/child/leaf", "value() uint: 7\n")
    public = "write 'pub import a/b: c' to re-export a symbol"
    path_hint = "use '/' in module import paths: 'import a/b'"
    cases = (
        ("pub import leaf.count", "pub import leaf: count", False),
        ("pub import dir.child.leaf", "pub import dir/child/leaf: value", False),
        ("pub import dir.child/leaf: value", "pub import dir/child/leaf: value", True),
        ("import dir.child/leaf.*", "import dir/child/leaf.*", True),
    )
    for exe in compilers:
        for broken, repaired, slash in cases:
            at = broken.index(".")
            write(cwd, "main", broken + "\nmain(): _=1\n")
            report = json.loads(run(exe, cwd, "check", "--fix", "--dry-run", "--json", status=1))
            row, = report["errors"]
            assert (row["code"], row["line"], row["col"], row["msg"]) == (
                "E010", 1, at + 1, path_hint if slash else public), row
            if slash:
                assert report["edits"] == [{"file": "main.qq", "p": [at, at + 1], "s": "/"}], report
                assert repaired == broken[:at] + "/" + broken[at + 1:]
            else:
                assert "fix" not in row and not report.get("edits"), report
            write(cwd, "main", repaired + "\nmain(): _=1\n")
            run(exe, cwd, "check")

        malformed = "pub import leaf.count { a; b }; bad(+): _=1"
        write(cwd, "main", malformed + "\n")
        report = json.loads(run(exe, cwd, "check", "--fix", "--dry-run", "--json", status=1))
        assert [(e["code"], e["col"]) for e in report["errors"]] == [
            ("E010", malformed.index(".") + 1), ("E014", malformed.index("+") + 1)], report
        assert not report.get("edits"), report


def field_signatures(compilers, cwd):
    # These names resolve to one declaration. Grouping by resolved type would erase the first spelling.
    imports = "import surface as api\nimport leaf\n"
    record = "struct Batch: a api.Row, _hidden api.Row, b leaf.Row, pkg c api.Slot<leaf.Row>, rows api.Row[api.N], flags byte[api.N+1]"
    write(cwd, "main", imports + record + "\n")
    for public in (False, True):
        flags = ["--pub"] if public else []
        expected = [("a", "api.Row"), ("b", "leaf.Row"), ("rows", "api.Row[api.N]"), ("flags", "byte[api.N + 1]")]
        if not public:
            expected.insert(1, ("_hidden", "api.Row"))
            expected.insert(3, ("c", "api.Slot<leaf.Row>"))
        for layout in (False, True):
            opts = ("--no-deps", *flags, *(["--layout"] if layout else []))
            texts = [run(exe, cwd, "sigs", *opts) for exe in compilers]
            assert texts[0] == texts[1], texts
            for exe in compilers:
                module, = json.loads(run(exe, cwd, "sigs", *opts, "--json"))["modules"]
                batch, = module["structs"]
                assert [(f["name"], f["ty"]) for f in batch["fields"]] == expected, batch
                if layout:
                    assert [f["offset"] for f in batch["fields"]] == ([0, 16, 32, 56] if public else [0, 8, 16, 24, 32, 56])
            if public and not layout:
                assert "struct Batch {a api.Row, b leaf.Row, rows api.Row[api.N], flags byte[api.N + 1]}" in texts[0], texts


def peer_scope(compilers, cwd):
    for folder, value in (("a", 3), ("b", 7)):
        (cwd / folder).mkdir(parents=True)
        write(cwd, folder + "/leaf", f"size() uint: {value}\n")
    a, b = "import a/leaf as left\n", "import b/leaf as right\n"
    for imports in (a + b, b + a):
        # Neither the first file's stem nor a generated collision name is an import.
        for source in ("import leaf\nmain() uint: 0\n", "main() uint: leaf.size()\n",
                       "main() uint: a_leaf.size()\n", "main() uint: b_leaf.size()\n"):
            write(cwd, "main", imports + source)
            for exe in compilers:
                result = json.loads(run(exe, cwd, "check", "--json", status=1))
                if [(e["code"], e["line"]) for e in result["errors"]] != [("E108", 3)]:
                    raise AssertionError((exe, imports, source, result))
        write(cwd, "main", imports + "main() uint: 10*left.size()+right.size()\n")
        for exe in compilers:
            run(exe, cwd, "run", "-t", "interp", status=37)

    # One module keeps its own leaf while the root gains and loses a peer.
    write(cwd, "a/api", "read() uint: leaf.size()\n")
    write(cwd, "main", "import a/api\nmain() uint: 10*api.read()+leaf.size()\n")
    with session(compilers[1], cwd, "main.qq") as query:
        for present in (False, True, False):
            if present:
                write(cwd, "leaf", "size() uint: 9\n")
            else:
                (cwd / "leaf.qq").unlink(missing_ok=True)
            live = query("c")
            if live != query("c", fresh=True) or live["ok"] != present:
                raise AssertionError((present, live))
            for exe in compilers:
                if present:
                    run(exe, cwd, "run", "-t", "interp", status=39)
                elif json.loads(run(exe, cwd, "check", "--json", status=1)) != live:
                    raise AssertionError((exe, live))


def ambiguity_hints(compilers, cwd):
    for module, value in (("a/leaf", 3), ("b/leaf", 7), ("other", 11)):
        (cwd / module).parent.mkdir(parents=True, exist_ok=True)
        write(cwd, module, f"clash() uint: {value}\nsize={value}\nVALUE={value}\n")
    write(cwd, "relay", "pub import a/leaf: clash\n")
    prefix = "ambiguous symbol 'clash', "
    for suffix in (".*", ": clash"):
        shadowed = f"import a/leaf{suffix}\nimport b/leaf{suffix}\n"
        ordered = f"import a/leaf{suffix}\nimport relay{suffix}\nimport b/leaf{suffix}\nimport other{suffix}\n"
        for imports, qualifiers in (
            (shadowed + "import a/leaf as left\nimport b/leaf as left\n", ()),
            (shadowed + "import a/leaf as left\n", (("leaf", 7), ("left", 3))),
            (ordered + "import relay as zed\nimport relay as ace\n", (("ace", 3), ("leaf", 7))),
        ):
            forms = [f"{alias}.clash" for alias, _ in qualifiers]
            hint = f"qualify as '{forms[0]}' or '{forms[1]}'" if forms else "use separate import aliases to qualify it"
            write(cwd, "main", imports + "main() uint: clash()\n")
            expected = [("E118", imports.count("\n") + 1, 14, prefix + hint)]
            rows = []
            for exe in compilers:
                result = json.loads(run(exe, cwd, "check", "--json", status=1))
                rows.append([(e["code"], e["line"], e["col"], e["msg"]) for e in result["errors"]])
            assert rows == [expected] * len(compilers), (imports, rows)
            if qualifiers:
                checks = "".join(f" assert({alias}.clash()=={value})\n" for alias, value in qualifiers)
                write(cwd, "main", imports + "main() uses panic:\n" + checks)
                for exe in compilers:
                    run(exe, cwd, "run", "-t", "interp")

    shadowed_qualifier_hints(compilers, cwd)

    # Loading a/leaf first gives b/leaf an internal name. The peer is still
    # available as leaf, even when a local hides the reexporting module.
    write(cwd, "b/alpha", "clash() uint: 11\n")
    write(cwd, "b/bridge", "pub import leaf: clash\n")
    write(cwd, "main", "import a/leaf as first\nimport b/app\nmain() uint: app.get()+first.clash()\n")
    base = "import alpha: clash\nimport bridge: clash\nget() uint:\n bridge=1\n _=leaf.clash()\n"
    for exe in compilers:
        write(cwd, "b/app", base + " clash()\n")
        result = json.loads(run(exe, cwd, "check", "--json", status=1))
        hint = prefix + "qualify as 'alpha.clash' or 'leaf.clash'"
        if [(e["code"], e["msg"]) for e in result["errors"]] != [("E118", hint)]:
            raise AssertionError((exe, result))
        for alias, value in (("alpha", 11), ("leaf", 7)):
            write(cwd, "b/app", base + f" {alias}.clash()\n")
            run(exe, cwd, "run", "-t", "interp", status=value + 3)


def shadowed_qualifier_hints(compilers, cwd):
    cases = (
        ("left", "clash", "struct Holder: n uint\nHolder.clash() uint: n\n"
         "main() uint:\n left=Holder{99}\n @()\n"),
        ("uint", "size", "Answer=@\nmain() uint: Answer\n"),
        ("left", "VALUE", "enum left: before, VALUE\nmain() uint: @ as uint\n"),
    )
    for alias, name, body in cases:
        for extra in ("", "import a/leaf as values\n"):
            imports = f"import a/leaf.*\nimport b/leaf.*\nimport a/leaf as {alias}\n" + extra
            forms = (f"leaf.{name}", f"values.{name}")
            hint = (f"qualify as '{forms[0]}' or '{forms[1]}'" if extra
                    else "use separate import aliases to qualify it")
            lead = imports + body.split("@")[0]
            line, col = lead.count("\n") + 1, len(lead.rsplit("\n", 1)[-1]) + 1
            expected = [("E118", line, col, f"ambiguous symbol '{name}', {hint}")]
            write(cwd, "main", imports + body.replace("@", name))
            for exe in compilers:
                errors = json.loads(run(exe, cwd, "check", "--json", status=1))["errors"]
                rows = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
                assert rows == expected, (imports, body, rows)
            if extra:
                for form, value in zip(forms, (7, 3)):
                    write(cwd, "main", imports + body.replace("@", form))
                    for exe in compilers:
                        run(exe, cwd, "run", "-t", "interp", status=value)


def enum_alias_lookup(compilers, cwd):
    cwd.mkdir()
    write(cwd, "left", "enum Wire: First, Tag\n")
    write(cwd, "right", "enum Wire: Tag, First\n")
    write(cwd, "steps", "advance(n uint) uint: n+100\nidentity<T>(v T) T: v\nMARK=7\nTag=61\n")
    write(cwd, "api", "pub import steps: advance, identity, MARK, Tag\n_secret() uint: 8\n")
    alias = "import api as Wire\n"
    one = "import left: Wire\n" + alias
    two = "import right: Wire\n" + one
    cases = (
        (two + """main() uint:
 step=Wire.advance
 if Wire.advance(3)!=103 || step(4)!=104 || Wire.identity(5)!=5: return 1
 if Wire.MARK!=7 || Wire.Tag!=61: return 2
 0
""", 0, ()),
        (one + "main() uint: (Wire.Tag as uint)+70\n", 71, ()),
        (two + """struct Local: n uint
Local.advance(n uint) uint: self.n+n
main() uint:
 Wire=Local{200}
 Wire.advance(3)
""", 203, ()),
        (two + "main():\n item Wire\n _=item\n", 0, ("E118",)),
        (two + "main() uint: Wire._secret()\n", 0, ("E113",)),
    )
    for source, status, codes in cases:
        write(cwd, "main", source)
        for exe in compilers:
            for flags in ((), ("--safety-cfg-cutover",)):
                report = json.loads(run(exe, cwd, "check", "--json", *flags, status=int(bool(codes))))
                actual = tuple(row["code"] for row in report.get("errors", ()))
                if (report.get("ok"), actual) != (not codes, codes):
                    raise AssertionError((exe, flags, source, report))
            if not codes:
                out = run(exe, cwd, "run", "-t", "interp", status=status)
                if out:
                    raise AssertionError((exe, source, out))


def check(compilers, cwd):
    write(cwd, "leaf", LEAF)
    write(cwd, "left", f"pub import leaf: {ITEMS}\n")
    write(cwd, "right", f'pub import "./leaf.qq": {ITEMS}\n')
    write(cwd, "surface", f"pub import left: {ITEMS}\npub import right: {ITEMS}\n")
    write(cwd, "main", PROGRAM)
    for exe in compilers:
        run(exe, cwd, "check", "--safety-cfg-cutover")
        for target in ("interp", "native"):
            run(exe, cwd, "run", "-t", target)

    field_signatures(compilers, cwd)
    dotted_import_repairs(compilers, cwd)
    write(cwd, "other", "count() uint: 12\n")
    write(cwd, "main", "import surface\nmain(): return\n")
    for text, code in (
        ("pub import left: count\npub import other: count", "E118"),
        ("pub import left: count\ncount() uint: 9", "E118"),
        ("pub import leaf: internal", "E113"),
        ("pub import leaf: _private", "E113"),
        ("pub import left: missing", "E108"),
    ):
        write(cwd, "surface", text + "\n")
        rows = []
        for exe in compilers:
            result = json.loads(run(exe, cwd, "check", "--json", status=1))
            rows.append([(e["code"], e["line"], e["col"], e["msg"]) for e in result["errors"]])
        assert rows[0] == rows[1] and [e[0] for e in rows[0]] == [code], (text, rows)

    import_alias_diagnostics(compilers, cwd)

    write(cwd, "main", "import surface\nmain() uint: surface.count()\n")
    public = "pub import left: count\n"
    write(cwd, "surface", public)
    with session(compilers[1], cwd, "main.qq") as query:
        for exported in (True, False, True):
            write(cwd, "surface", public if exported else public.removeprefix("pub "))
            live = query("c")
            assert live == query("c", fresh=True) and live["ok"] == exported, live
            if not exported:
                assert [e["code"] for e in live["errors"]] == ["E108"], live

    peer_scope(compilers, cwd / "peers")
    ambiguity_hints(compilers, cwd / "ambiguous")
    enum_alias_lookup(compilers, cwd / "enum_alias")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-public-import-") as tmp:
        check((args.qqc.resolve(), args.qq.resolve()), Path(tmp))
    print("Public imports agree across calls, layouts, patterns, visibility and warm revisions")


def import_alias_diagnostics(compilers, cwd):
    select = "select symbols by their declared names. Use 'import a/b as m' to alias a module"
    public = "use 'pub import a/b: c' to re-export a symbol without a module alias"
    for text, token, msg in (
        ("import leaf: count as renamed", "as", select),
        ('pub import "./leaf.qq": count, choose as renamed', "as", select),
        ("pub import leaf as api: count", "import", public),
        ("pub import leaf: count as renamed; pub import leaf", "as", select),
    ):
        write(cwd, "main", f"{text}\nmain(): return\n")
        expected = [("E012", 1, text.index(token) + 1, msg)]
        if ";" in text:
            expected.append(("E012", 1, text.rindex("import") + 1, "list the names to re-export after `:`"))
        for exe in compilers:
            result = json.loads(run(exe, cwd, "check", "--json", status=1))
            actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in result["errors"]]
            assert actual == expected, (text, exe, actual)


if __name__ == "__main__":
    main()
