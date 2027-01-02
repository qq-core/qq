#!/usr/bin/env python3
"""Check parser recovery, value locations and late array widening."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
K = "const K byte[3] = [65,66,67]\n"

# Marks identify the responsible value even when it spans a different line from its label.
INVALID = (
    ("E116", "noop(): _=1\nf(): _=[1,@noop()]\n"),
    ("E116", """struct S: n uint
f() S: S{n=(
 @false)}
"""),
    ("E116", """packed struct Row: tag byte, items uint[2]
struct View: values const []uint
read(p *Row) View: View{values=@p.items}
"""),
    ("E114", K + "f(b bytes): _=[b,@K,@K]\n"),
    ("E114", K + "f(b bytes): _=[@K,b]\n"),
    ("E114", K + "f(b bytes): x bytes[2]=[@K,b]\n"),
    ("E116", """packed struct Row: tag byte, items uint[2]
f(p *Row,a []uint,c const []uint): _=[a,@p.items,c]
"""),
    ("E116", "f(): x uint[2]=[1,@false]\n"),
)
VALID = K + """check(b bytes,s str,c const []byte):
 x=[b,K,s]
 y=[b,K,c]
 assert(x[0]=="xy" && x[1]=="ABC" && x[2]=="end")
 assert(y[0][0]==120 && y[1][2]==67 && y[2][0]==122)
test "late read-only element":
 a byte[2]=[120,121]
 check(a,"end","z")
"""
AMBIGUOUS_CLOSE = (
    """struct Leaf: n uint
Leaf.close(): n=0
struct Hook: item Leaf
Hook.reset(c bool):
 if c: self.item.close()
main() { h=Hook{Leaf{1}}; h.reset(true); h.item.close() }
""",
    """struct Leaf: n uint
Leaf.close(): n=0
struct Hook: item Leaf
Hook.reset(c bool):
 while c { self.item.close(); return }
main() { h=Hook{Leaf{1}}; h.reset(true); h.item.close() }
""",
)


def quoted_import_selectors(src, run):
    leaf = src.parent / "leaf.é.qq"
    leaf.write_text("enum Shade: Dark, Light\nN=5\n", encoding="utf-8")
    message = "use ':' to select names from a quoted module path"
    preview = ("check", "--fix", "--dry-run")
    body = "\nmain(): _=Shade.Dark\n"
    try:
        for prefix, suffix in (("import", ".Shade"), ("pub import", " . Shade, N,")):
            name = f'{prefix} "./{leaf.name}"'
            text = name + suffix + body
            at = text.encode().index(b".", len(name.encode()))
            src.write_text(text, encoding="utf-8")
            report = run(*preview)
            row, = report["errors"]
            if (row["code"], row["line"], row["col"], row["msg"]) != ("E010", 1, at + 1, message):
                raise AssertionError(row)
            if row["fix"] != {"line": 1, "p": [at, at + 1], "old": ".", "new": ":"}:
                raise AssertionError(row)
            if report["edits"] != [{"file": src.name, "p": [at, at + 1], "s": ":"}]:
                raise AssertionError(report)
            raw = text.encode()
            src.write_bytes(raw[:at] + b":" + raw[at + 1:])
            if not run("check", status=0)["ok"]:
                raise AssertionError((src.name, src.read_text(encoding="utf-8")))

        head = f'pub import "./{leaf.name}"'
        for suffix, fixes in ((".Shade", True), (".Shade as alias", False), (".Shade,,", False)):
            text = f"{head}{suffix}; bad(+): _=1\n"
            raw = text.encode()
            src.write_bytes(raw)
            dot = len(head.encode())
            report = run(*preview)
            first, later = report["errors"]
            if (first["code"], first["col"], first["msg"]) != ("E010", dot + 1, message):
                raise AssertionError(first)
            if (later["code"], later["line"], later["col"]) != ("E014", 1, raw.index(b"+") + 1):
                raise AssertionError(later)
            if not (("fix" in first) == fixes and bool(report.get("edits")) == fixes):
                raise AssertionError(report)

        src.write_text(f'import "./{leaf.name}" . *' + body, encoding="utf-8")
        if not run("check", status=0)["ok"]:
            raise AssertionError((src.name, src.read_text(encoding="utf-8")))
        src.write_text(f'{head} . *\nmain(): _=1\n', encoding="utf-8")
        row, = run(*preview)["errors"]
        if not (row["code"] == "E012" and "fix" not in row):
            raise AssertionError(row)
    finally:
        leaf.unlink()


def import_repairs(src, run):
    quoted_import_selectors(src, run)
    body = "\nmain(): _=1\n"
    slash = "use '/' in module paths, as in 'import std/str'"
    group = "write one import per module, as in 'import a/b'"
    public = "write 'pub import a/b: c' to re-export a symbol"
    cases = (
        ("import std@::str", "E010", slash, "import std/str"),
        ("import std@::str as text", "E010", slash, "import std/str as text"),
        ("import std@::str::Buf", "E010", "write 'import std/str: Buf' to select a module symbol", "import std/str: Buf"),
        ("import std@::str::{\n Buf,\n buf_new,\n}", "E010", "write 'import std/str: a, b' to select symbols", "import std/str: Buf, buf_new"),
        ("import std@::{\n str,\n vec,\n}", "E010", "write 'import a/b' for a module or 'import a: b' for a symbol", "import std/str\nimport std/vec"),
        ("import std/@{str,vec}", "E010", group, "import std/str\nimport std/vec"),
        ("import std/wrong/@{\n str,\n vec,\n}", "E010", group, None),
        ("import std/str: @{\n Buf,\n}", "E010", "write 'import a: b, c' to select symbols", "import std/str: Buf"),
        ("pub import std@::str", "E010", public, "pub import std/str: Buf"),
        ("pub import std@::str::Buf", "E010", "write 'pub import std/str: Buf' to select a module symbol", "pub import std/str: Buf"),
        ("pub import std/str: @{Buf}", "E010", public, "pub import std/str: Buf"),
        ("@import std", "E108", "unknown module 'std' (list modules with 'qq std')", None),
        ("@import stdo/str", "E108", "unknown module 'stdo/str'", None),
    )
    for marked, code, message, repaired in cases:
        at = marked.index("@")
        broken = marked.replace("@", "")
        src.write_text(broken + body)
        rows = run("check")["errors"]
        if [(e["code"], e["line"], e["col"], e["msg"]) for e in rows] != [
            (code, 1, at + 1, message)
        ]:
            raise AssertionError((marked, rows))
        if message == slash:
            if rows[0]["fix"] != {"line": 1, "p": [at, at + 2], "old": "::", "new": "/"}:
                raise AssertionError(rows)
            if broken[:at] + rows[0]["fix"]["new"] + broken[at + 2:] != repaired:
                raise AssertionError((broken, repaired, rows[0]))
        else:
            if "fix" in rows[0]:
                raise AssertionError(rows)
        if repaired is not None:
            src.write_text(repaired + body)
            if not run("check", status=0)["ok"]:
                raise AssertionError((src.name, src.read_text(encoding="utf-8")))

    src.write_text("import std/{\nstr,\nvec,\n}; bad(+): _=1\n")
    rows = run("check")["errors"]
    if [(e["code"], e["line"], e["col"]) for e in rows] != [("E010", 1, 12), ("E014", 4, 8)]:
        raise AssertionError(rows)

    # A real path still goes to the resolver, even when the project also uses the SDK.
    src.write_text('import "../escape"' + body)
    rows = run("check")["errors"]
    if not (len(rows) == 1 and rows[0]["code"] == "E001" and "unsafe import path '../escape'" in rows[0]["msg"]):
        raise AssertionError(rows)
    (src.parent / "std.qq").write_text("n() uint: 1\n")
    src.write_text("import std\nmain(): assert(std.n()==1)\n")
    if not run("check", status=0)["ok"]:
        raise AssertionError((src.name, src.read_text(encoding="utf-8")))
    (src.parent / "std.qq").unlink()


def optional_owner_repairs(src, run):
    owner = "struct Owner: n uint\nOwner.close(): n=0\n"
    record = ("cannot move this owning optional. For read-only access, bind a const pointer to the record "
              "('p const *Record'), then use 'if value = p.field:'")
    field = ("cannot move this owning optional. Import 'std/opt'. "
             "Use 'opt.take(&obj.field)' to move it or 'opt.as_ref(&obj.field)' to borrow it")
    slot = ("cannot move this owning optional. For read-only access, use 'p const *?T = &place', "
            "then read the payload inside 'if value = *p:'")
    checked = "cannot move an owning value out of checked indexing. Check the bounds first, then borrow the element with '&a[i]'"
    fields = (
        ("struct Row: value ?Owner", "s *Row", field),
        ("packed struct Row: tag byte, value ?Owner", "s *Row", record),
        ("struct Row: value ?Owner", "s Row", field),
    )
    places = (
        ("q *?Owner", "*q", "while value = @expr: return value.n"),
        ("a const []?Owner", "a[0]", "if value = @expr: return value.n"),
        ("q *?Owner", "*q", "value = @expr else return 0\n return value.n"),
    )
    generic_moves = (
        (owner + "read(q *?Owner): value = @*q\n", "cannot move owning value"),
        (owner + "struct Row: value ?Owner\nmake() Row: Row{Owner{1}}\nread(): if v = @make().value: _=v.n\n",
         "cannot move owning field"),
        ("import std/cell\nstruct CellOwner: cell cell.Cell<uint>\nCellOwner.close(): _=1\n"
         "read(q *?CellOwner): if v = @*q: _=v.cell.get()\n", "cannot move owning value"),
    )

    def expect(marked, message, flags, exact=True):
        prefix = marked.split("@", 1)[0]
        row = prefix.count("\n") + 1
        col = len(prefix.rsplit("\n", 1)[-1]) + 1
        src.write_text(marked.replace("@", ""))
        errors = run("check", *flags)["errors"]
        if [(e["code"], e["line"], e["col"]) for e in errors] != [("E123", row, col)]:
            raise AssertionError((marked, errors))
        found = errors[0]["msg"]
        if not (found == message if exact else found.startswith(message)):
            raise AssertionError((marked, errors))

    def repaired(source, flags):
        src.write_text(source, encoding="utf-8")
        if not run("check", *flags, status=0)["ok"]:
            raise AssertionError((src.name, src.read_text(encoding="utf-8")))

    for flags in ((), ("--safety-cfg-shadow",), ("--safety-cfg-cutover",)):
        for decl, param, message in fields:
            head = owner + f"{decl}\nread({param}) uint:\n "
            expect(head + "if value = @s.value: return value.n\n 0\n", message, flags)
            if message == field:
                expect(head + "use value = @s.value else return 0\n return value.n\n", field, flags)
                imported = "import std/opt\n" + head
                repaired(imported + "use value = opt.take(&s.value) else return 0\n"
                         " assert(s.value == none)\n return value.n\n", flags)
                repaired(imported + "if value = opt.as_ref(&s.value): return value.n\n 0\n", flags)
            else:
                repaired(head + "p const *Row = s\n if value = p.value: return value.n\n 0\n", flags)
        receiver = owner + "struct Row: value ?Owner\nRow.read() uint:\n "
        expect(receiver + "if value = @self.value: return value.n\n 0\n", field, flags)
        repaired(receiver + "p const *Row = self\n if value = p.value: return value.n\n 0\n", flags)
        for param, place, statement in places:
            head = owner + f"read({param}) uint:\n "
            expect(head + statement.replace("expr", place) + "\n 0\n", slot, flags)
            repaired(head + f"p const *?Owner = &{place}\n if value = *p: return value.n\n 0\n", flags)
        head = owner + "read(a const []Owner, i uint) uint:\n "
        expect(head + "if value = @a?[i]: return value.n\n 0\n", checked, flags)
        repaired(head + "if i<a.len:\n  p const *Owner = &a[i]\n  return p.n\n 0\n", flags)
        for marked, message in generic_moves:
            expect(marked, message, flags, exact=False)


def check(tool, folder):
    def run(*args, status=1):
        p = subprocess.run([tool, *args, "--json", "main.qq"], cwd=folder, env=dict(os.environ, QQ_NO_CACHE="1"),
                           text=True, capture_output=True, timeout=20)
        if p.returncode != status:
            raise AssertionError((tool, args, p.stdout, p.stderr))
        return json.loads(p.stdout)

    src = folder / "main.qq"
    import_repairs(src, run)
    optional_owner_repairs(src, run)
    # A bad method and a misplaced block each produce one error. The next declaration still parses.
    src.write_text("""import str/
import str: a,42
type = bad
iface I { fn !42(x,y uint), ok() }
if true:
 return 8
bad(+): _=1
f(x const uint): _=x
p(xs []uint): for i,x xs { _=x }
g():
 x=0..1
h() { _=3
""")
    rows = run("check")["errors"]
    if [(e["line"], e["col"], e["code"], e["msg"]) for e in rows] != [
        (1, 12, "E011", "expected module path segment, found newline"),
        (2, 15, "E011", "expected imported symbol, found integer"),
        (3, 6, "E011", "expected error alias name, found '='"),
        (4, 15, "E019", "expected interface method name, found integer"),
        (5, 1, "E012", "unexpected 'if' at top level (put statements inside a function)"),
        (7, 5, "E014", "unexpected '+' in parameter list"),
        (8, 11, "E010", "expected `*` or `[]` after `const`, found 'uint'"),
        (9, 23, "E010", "expected `in`, found 'xs'"),
        (11, 5, "E010", "unexpected '..' in statement"),
        (13, 1, "E010", "expected `}`, found end of file"),
    ]:
        raise AssertionError((tool, rows))
    for code, marked in INVALID:
        expected = []
        for line, text in enumerate(marked.splitlines(), 1):
            col = 1
            for piece in text.split("@")[:-1]:
                col += len(piece)
                expected.append((code, line, col))
        src.write_text(marked.replace("@", ""), encoding="utf-8")
        rows = run("check")["errors"]
        if [(e["code"], e["line"], e["col"]) for e in rows] != expected:
            raise AssertionError((tool, marked, rows))
    # A later unresolved name cannot erase an earlier immutable conversion.
    src.write_text(K + "f(b bytes): _=[b,K,missing]\n")
    errors = run("check")["errors"]
    if sorted((e["code"], e["col"]) for e in errors) != [("E108", 20), ("E114", 18)]:
        raise AssertionError(errors)
    for marked in AMBIGUOUS_CLOSE:
        src.write_text(marked, encoding="utf-8")
        rows = run("check")["errors"]
        if [(e["code"], e["line"], e["col"]) for e in rows] != [
            ("E123", 6, 27), ("E123", 6, 42)
        ]:
            raise AssertionError((tool, marked, rows))
    field_move = ("cannot move owning field out of struct. Borrow with '&' for access "
                  "or use 'mem.replace' on a live mutable field")

    def reject_move(source, line, col, mode):
        src.write_text(source, encoding="utf-8")
        rows = run("check", *mode)["errors"]
        actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in rows]
        help_text = "use '.take()' on a live mutable field if it returns the whole field value"
        if (actual != [("E123", line, col, field_move)] or rows[0].get("help") != help_text
                or "fix" in rows[0] or "suggest" in rows[0]):
            raise AssertionError((tool, mode, rows))

    # Both repairs work on a stream. A compound owner below has no take method.
    stream_move = """import std/net
struct Job: stream net.TcpStream
_touch(p *net.TcpStream): _=p
serve(job Job) uses io net:
 use s=job.stream
 _touch(&s)
"""
    stream_borrow = stream_move.replace("use s=job.stream", "s=&job.stream").replace("_touch(&s)", "_touch(s)")
    for mode in ((), ("--safety-cfg-shadow",), ("--safety-cfg-cutover",)):
        reject_move(stream_move, 5, 8, mode)
        for repaired in (stream_borrow, stream_move.replace("job.stream", "job.stream.take()")):
            src.write_text(repaired, encoding="utf-8")
            if not run("check", *mode, status=0)["ok"]:
                raise AssertionError((tool, mode, repaired))

    # A compound owning return cannot borrow from its local source. Extract its owning member.
    field_return = """import std/str
struct Query: name str.Buf
struct Parser: q Query, token str.Buf

parse(p *Parser) Query uses alloc:
 return p.q
"""
    for mode in ((), ("--safety-cfg-cutover",)):
        reject_move(field_return, 6, 9, mode)
        for head, value in (("", "Query{p.q.name.take()}"),
                            ("import std/mem\n", 'mem.replace(&p.q, Query{str.buf_from("replacement")})')):
            src.write_text(head + field_return.replace("return p.q", "return " + value), encoding="utf-8")
            if not run("check", *mode, status=0)["ok"]:
                raise AssertionError((tool, mode, value))

    src.write_text(VALID, encoding="utf-8")
    if run("test", "-t", "interp", status=0)["passed"] != 1:
        raise AssertionError((tool, "expected one interpreter test to pass"))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    p.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    opts = p.parse_args()
    with tempfile.TemporaryDirectory() as td:
        for exe in (opts.qqc, opts.qq):
            check(exe.resolve(), Path(td))
    print("PASS import repairs, parser recovery, value locations and read-only widening")
