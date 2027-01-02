#!/usr/bin/env python3
"""Check field access through projections and across module revisions."""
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
API = """struct Leaf: n uint
Leaf.inc(): n++
Leaf.read() uint: n
Leaf.ptr() *uint: &n
struct Row: readonly part Leaf, peer Leaf, readonly x,y uint, z uint
struct Slot<T>: readonly item T, sibling T
struct View: readonly leaves []Leaf
struct Upper: readonly Item: uint, pkg readonly hidden uint
struct Old: readonly Leaf
struct Grid: readonly a,b [2]uint, c uint[2], pkg readonly d [2]Leaf
struct Suffix: readonly Leaf[2]
sum(a,b [2]uint) uint: a[0]+b[1]
Row.set(n uint): part.n=n
row() Row: Row{Leaf{3}, Leaf{4}, 5, 6, 7}
"""
VALID = """import api
main() uses panic:
 r=api.row()
 r.set(8)
 r.peer.inc()
 r.z+=1
 assert(r.part.read()==8 && r.peer.n==5 && r.x+r.y+r.z==19)
 a=api.Row{z=2}
 assert(a.x==0 && a.z==2)
 copy=api.Row{z=r.x,peer=r.part}
 copy.peer.inc()
 assert(copy.peer.n==9 && r.part.n==8 && copy.z==5)
 b=api.Old{api.Leaf{7}}
 b.readonly.inc()
 assert(b.readonly.read()==8)
"""
DIRECT_WRITES = {
    "f(r *api.Row): r.x=4": "x",
    "f(use r *api.Row): y+=2": "y",
}
CONST_WRITE = "f(r const *api.Row): r.z=4"
BAD = (
    CONST_WRITE,
    "f(g *api.Grid): g.b[1]=4",
    "f(r *api.Row):\n with r\n part.inc()",
    "f(r *api.Row):\n p=&r.part.n\n *p=4",
    "f(r *api.Row) *uint: r.part.ptr()",
    "f(r *api.Slot<api.Leaf>): r.item.inc()",
    "f(r *api.View):\n a=r.leaves\n a[0].inc()",
    "f() api.Row: api.Row{x=1}",
    "f() api.Row: api.Row{api.Leaf{4}}",
    "f(x uint) api.Row: api.Row{=x}",
    "f(r *api.Row):\n for field in api.Row.fields: if field.name==\"x\": *field.ptr(r)=1",
)


def expect(actual, expected, context=None):
    if actual != expected:
        raise AssertionError((context, expected, actual))


def invoke(exe, cwd, *args, status=0):
    p = subprocess.run(
        [exe, *args], cwd=cwd, capture_output=True, text=True, timeout=25,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", TMPDIR=str(cwd)),
    )
    expect(p.returncode, status, (exe, args, p.stdout, p.stderr))
    return p.stdout


def signatures(compilers, cwd):
    for flags in ((), ("--pub",)):
        for options in ((), ("--layout",), ("--json", "--layout")):
            outputs = [invoke(exe, cwd, "sigs", "--no-deps", *flags, *options, "api.qq") for exe in compilers]
            if "--json" in options:
                records = [json.loads(out)["modules"][0]["structs"] for out in outputs]
                expect(records[0], records[1])
                fields = {s["name"]: s["fields"] for s in records[0]}
                expect([f["name"] for f in fields["Row"] if f.get("readonly")], ["part", "x", "y"])
                expect([f["name"] for f in fields["Slot"] if f.get("readonly")], ["item"])
                for name in ("Old", "Suffix"):
                    field = fields[name][0]
                    expect((field["name"], bool(field.get("readonly"))), ("readonly", False), name)
                expect([f["name"] for f in fields["Grid"] if f.get("readonly")], ["a", "b"] if flags else ["a", "b", "d"])
                expect(len(fields["Upper"]) == 1, bool(flags), fields["Upper"])
                continue
            expect(outputs[0], outputs[1])
            if not options:
                structs = [s for s in outputs[0].splitlines() if s.startswith("struct ")]
                for signature in (
                    "struct Row {readonly part Leaf, peer Leaf, readonly x, y uint, z}",
                    "struct Slot<T> {readonly item T, sibling T}",
                    "struct Old {readonly Leaf}",
                ):
                    if signature not in structs:
                        raise AssertionError((signature, structs))
                (cwd / "copy.qq").write_text("\n".join(structs) + "\n", encoding="utf-8")
                for exe in compilers:
                    replay = invoke(exe, cwd, "sigs", "--no-deps", "copy.qq")
                    expect(replay.splitlines()[1:], structs, exe)


def revisions(qq, cwd):
    api = cwd / "api.qq"
    (cwd / "main.qq").write_text("import api\nf(r *api.Row): r.x=1\n", encoding="utf-8")
    with session(qq, cwd, "main.qq") as query:
        for frozen in (True, False, True):
            api.write_text(API if frozen else API.replace("readonly x,y", "x,y"), encoding="utf-8")
            live = query("c")
            expect(live, query("c", fresh=True))
            expect(live["ok"], not frozen, live)
            if frozen:
                expect([e["code"] for e in live["errors"]], ["E114"], live)


def field_modifier_diagnostic(compilers, cwd):
    source = cwd / "main.qq"
    hint = "field declarations do not take a 'pub' modifier"
    for text, line, col, message in (
        ("pub struct Layer:\n pub name uint\n\nmain():\n l=Layer{name=1}\n _=l.name\n", 2, 2, hint),
        ("struct Pair { pub x: uint[(2 >= 1) as uint] }\n", 1, 15, hint),
        ("struct Pair { pub _x uint }\n", 1, 15, hint),
        ("enum Packet: ok(pub x uint)\n", 1, 17, hint),
        ("enum Packet: ok(pub *uint)\n", 1, 17, hint),
        ("struct Pair { 1 }\n", 1, 15, "expected field name, found integer"),
    ):
        source.write_text(text, encoding="utf-8")
        for exe in compilers:
            for flags in ((), ("--fix",)):
                row = json.loads(invoke(exe, cwd, "check", "--json", *flags, "main.qq", status=1))
                error, = row["errors"]
                expect((error["code"], error["line"], error["col"], error["msg"]), ("E011", line, col, message), row)
                expect(("fix" in error, bool(row.get("edits"))), (False, False), row)
                expect(source.read_text(encoding="utf-8"), text, row)

    generic = "expected field name, found 'pub'"
    for text, line, col, message in (
        ("struct Pair { x uint\npub struct Other: a uint\n", 2, 1, generic),
        ("struct Pair { x uint\npub value() uint: 7\n", 2, 1, generic),
        ("struct Pair { x uint\npub LIMIT:uint=7\n", 2, 1, generic),
        ("struct Pair { x uint\npub LIMIT:(\n uint\n)=7\n", 2, 1, generic),
        ("struct Pair { pub x uint\n LIMIT = 7\n}\n", 1, 15, hint),
    ):
        source.write_text(text, encoding="utf-8")
        for exe in compilers:
            row = json.loads(invoke(exe, cwd, "check", "--json", "--fix", "main.qq", status=1))
            first = row["errors"][0]
            expect((first["code"], first["line"], first["col"], first["msg"]), ("E011", line, col, message), row)
            expect(bool(row.get("edits")), False, row)
            expect(source.read_text(encoding="utf-8"), text, row)


def reserved_field_diagnostic(compilers, cwd):
    source = cwd / "main.qq"
    hint = "'fail' is reserved. Use 'failed' or another name."
    invalid = "struct Row:\n fail byte\nmain():\n r=Row{fail=1}\n _=r.fail\n"
    invalid += 'pub fn fail(reason str): _=reason\nreport(): fail("missing")\n'
    valid = invalid.replace("fail", "failed")
    valid += "read() uint!bad: fail bad\ngive() uint!bad(uint): fail bad(1)\n"
    expected = [("E011", line, col, hint) for line, col in ((2, 2), (4, 8), (5, 6), (6, 8))]
    expected.append(("E011", 7, 15, "write 'fail tag(value)' to return an error. Use a different name for a function"))
    for exe in compilers:
        for mode in ((), ("--safety-cfg-cutover",)):
            source.write_text(invalid, encoding="utf-8")
            row = json.loads(invoke(exe, cwd, "check", "--json", *mode, "main.qq", status=1))
            actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
            expect(actual, expected, (exe, mode))
            source.write_text(valid, encoding="utf-8")
            invoke(exe, cwd, "check", *mode, "main.qq")
            # Keep parsing each signature and the named test between them.
            text = 'test(x uint) uint: x\ntest "ok": assert(true)\npub fn test(): assert(true)\n'
            source.write_text(text, encoding="utf-8")
            row = json.loads(invoke(exe, cwd, "check", "--json", *mode, "main.qq", status=1))
            test_hint = "'test' is reserved. Rename the function or quote the test name."
            actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
            expect(actual, [("E011", 1, 1, test_hint), ("E011", 3, 8, test_hint)], (exe, mode))
            for text in ("test(x uint\n", "test(a, f()): assert(true)\n"):
                source.write_text(text, encoding="utf-8")
                row = json.loads(invoke(exe, cwd, "check", "--json", *mode, "main.qq", status=1))
                expect(row["errors"][0]["code"], "E013", (exe, mode))


def check(compilers, cwd):
    field_modifier_diagnostic(compilers, cwd)
    reserved_field_diagnostic(compilers, cwd)
    (cwd / "api.qq").write_text(API, encoding="utf-8")
    source = cwd / "main.qq"
    source.write_text(VALID, encoding="utf-8")
    for exe in compilers:
        for mode in ((), ("--safety-cfg-cutover",)):
            invoke(exe, cwd, "check", *mode, "main.qq")
        for target in ("interp", "native"):
            invoke(exe, cwd, "run", "-t", target, "main.qq")
    for program in (*DIRECT_WRITES, *BAD):
        source.write_text("import api\n" + program + "\n", encoding="utf-8")
        for mode in ((), ("--safety-cfg-cutover",)):
            rows = []
            for exe in compilers:
                out = invoke(exe, cwd, "check", "--json", *mode, "main.qq", status=1)
                rows.append([(e["code"], e["line"], e["col"], e["msg"]) for e in json.loads(out)["errors"]])
            expect(rows[0], rows[1], (program, mode))
            expect([e[0] for e in rows[0]], ["E114"], (program, mode, rows))
            if name := DIRECT_WRITES.get(program):
                expect(rows[0][0][3], f"cannot assign to readonly field '{name}' outside its defining module", program)
            elif program == CONST_WRITE:
                expect(rows[0][0][3], "cannot mutate through 'const' pointer or immutable target", program)
    signatures(compilers, cwd)
    revisions(compilers[1], cwd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-readonly-") as tmp:
        check((args.qqc.resolve(), args.qq.resolve()), Path(tmp))
    print("Readonly field access, signatures and warm revisions agree")


if __name__ == "__main__":
    main()
