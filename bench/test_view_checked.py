#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check how qq view projects calls, guards and loops across module boundaries."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from view_imports import guard_results, sdk_lengths

ROOT = Path(__file__).resolve().parents[1]

# The three receivers supply different result counts for the same method name.
MODEL = """struct Data: n uint
Data.iter() [2]uint: [n,n+1]
Data.read() (uint,uint)!empty:
 if n==0: fail empty
 (n,n+1)
struct Cursor: n uint
Cursor.next() ?(uint,uint):
 if n==0: return none
 n--
 (n+3,n+7)
Cursor.read() void!empty:
 if n==0: fail empty
struct Box<T>: value T
Box<T>.read(ok bool) T!empty:
 if !ok: fail empty
 value
Box<T>.pair() (uint,uint)!empty: (2,3)
Box<T>.iter() Cursor: Cursor{n=1}
pick<T>(x T,ok bool) T!empty:
 if !ok: fail empty
 x
both(x uint) (uint,uint): (x,x+1)
same(x (uint,uint)) (uint,uint): x
checked(x (uint,uint)) (uint,uint)!empty: x
"""
CALLER = """sum(cursor model.Cursor,data model.Data,box model.Box<uint>) uint!empty:
 cursor.read()?
 x,y=data.read()?
 total=box.read(true)?
 for a,b in cursor: total+=a+b
 for i,n in data.iter(): total+=i+n
 total+x+y
"""
COLLISION = """import model
struct Box<T>: value T
Box<T>.pair() void!empty: return
Box<T>.iter() [2]uint: [0,1]
sum(box model.Box<uint>) uint!empty:
 _=box.pair()?
 total uint=0
 for key,value in box.iter(): total+=key+value
 total
"""
SHADOW = """import model
import std/map: Map
struct Key: n uint
Key.pair() void!empty: return
Key.iter() [2]uint: [0,1]
apply<Key,Map>(k Key,m Map) uint!empty:
 _=k.pair()?
 total uint=0
 for a,b in k.iter(): total+=a+b
 for key,value in m: total+=key+value
 total
identity<Key>(k Key) Key: k
read(k model.Box<uint>,m model.Cursor) uint!empty:
 alias=identity(k)
 _=alias.pair()?
 apply(k,m)?
"""
ELEMENT = """import std/bytes: Reader
struct Counter: n uint
Counter.u8() void!empty:
 if n==0: fail empty
readers<Reader>(x Reader) [1]Reader: [x]
count(c Counter,input Reader) uint!empty|short:
 for r in readers(c): _=r.u8()?
 _=input.u8()?
 0
"""
SPECIALIZED = """import model
sum<T>(box model.Box<T>,entries model.Cursor) uint!empty:
 a,b=box.pair()?
 total=a+b
 for key,value in entries: total+=key+value
 total
concrete(box model.Box<uint>,entries model.Cursor) uint!empty: sum(box,entries)?
"""
MIXED = """import model
sum<T>(items T) uint:
 total uint=0
 for a,b in items: total+=a+b
 total
both(cursor model.Cursor,numbers [2]uint) uint:
 sum(cursor)+sum(numbers)
"""
GENERIC = """import model
call<T>(x T,f fn(T) T) uint!empty:
 _=f(x)?
 0
apply<T>(x T,g fn(T) T!empty) uint!empty:
 _=g(x)?
 0
consume(stop fn() void!empty,pair fn() (uint,uint)!empty) uint!empty:
 stop()?
 _=pair()?
 0
take(box model.Box<(uint,uint)>,x (uint,uint)) uint!empty:
 _=box.read(true)?
 _=model.pick(x,true)?
 _=model.both(1)?
 _=apply(x,model.checked)?
 call(x,model.same)?
"""
FREE = """struct Local: n uint
Local.both(x uint) void!empty: return
local(model Local) uint!empty:
 _=model.both(1)?
 0
free() uint!empty:
 _=model.both(1)?
 0
"""
PEER = """sum() uint:
 total uint=0
 for i,n in map.new(): total+=i+n
 total
"""
PROJECT = """import std/fs
read(path str) uint!gone:
 _=fs.remove(path)?
 1
"""
REPLACEMENT = """remove(path str) uint!gone:
 if path.len==0: fail gone
 path.len
"""
EXPECTED = {
    "go": ("if err := cursor.read()", "x, y, err := data.read()", "total, err := box.read(true)"),
    "python": ("for a, b in cursor:", "for i, n in enumerate(data.iter()):"),
    "js": ("for (const [a, b] of cursor) {", "for (const [i, n] of data.iter().entries()) {"),
}


def go_loop_buffers(run, root, failures):
    sdk = root / "loop-sdk"
    sdk.mkdir()
    (sdk / "str.qq").write_text("struct Token: len uint\nToken.close(): return\nbuf_from(s str) Token: Token{s.len}\n")
    for name, selected in (("to_upper", None), ("buf_from", sdk)):
        source = f'import std/str as s\n_f() uses io alloc:\n for _..2:\n  use b=s.{name}("ab")\n  print_u(b.len)\n'
        (root / "buffers.qq").write_text(source, encoding="utf-8")
        run("check", "--no-cache", "buffers.qq", sdk=selected)
        output = run("view", "--style", "go", "buffers.qq", sdk=selected)
        if (" := b.close" in output) != (selected is None) or ("onBlockExit(" in output) != (selected is not None):
            failures.append(f"Go loop cleanup for {name}\n{output}")


def check(qq, root):
    def run(*args, sdk=None, cwd=root):
        options = {} if sdk is None else {"env": dict(os.environ, QQ_STD=str(sdk))}
        result = subprocess.run([qq, *args], cwd=cwd, capture_output=True, text=True, timeout=30, **options)
        if result.returncode or result.stderr:
            raise AssertionError(result)
        return result.stdout

    (root / "local.qq").write_text(MODEL + CALLER.replace("model.", ""), encoding="utf-8")
    (root / "caller.qq").write_text("import model\n" + CALLER, encoding="utf-8")
    # A missing dependency must still allow a syntax-only preview.
    if "func sum(" not in run("view", "--style", "go", "caller.qq"):
        raise AssertionError("missing preview for an unresolved import")
    (root / "model.qq").write_text(MODEL, encoding="utf-8")

    # A local SDK can change a generic function's result count. An unused
    # caller has no specialization, but the written result is still known.
    selected = root / "sdk-as-imported"
    selected.mkdir()
    (selected / "fs.qq").write_text(
        "remove<T>(x T) (uint,uint)!gone:\n if false: fail gone\n (1,2)\n", encoding="utf-8")
    (root / "width.qq").write_text(
        "import std/fs\nread<T>(x T) uint!gone:\n _=fs.remove(x)?\n 1\n"
        "concrete(x uint) uint!gone:\n _=fs.remove(x)?\n 1\n", encoding="utf-8")
    run("check", "--no-cache", "width.qq", sdk=selected)
    width = run("view", "--style", "go", "width.qq", sdk=selected)
    if width.count("if _, _, err := fs.remove(x)") != 2:
        raise AssertionError(width)

    (selected / "path.qq").write_text("base(s str) [1]uint: [s.len]\n", encoding="utf-8")
    (root / "range.qq").write_text(
        "import std/path\ncount<T>(s str) uint:\n xs=path.base(s)\n n=0\n"
        " for x in path.base(s): n+=x\n for x in xs: n+=x\n n\n", encoding="utf-8")
    run("check", "--no-cache", "range.qq", sdk=selected)
    ranges = run("view", "--style", "go", "range.qq", sdk=selected)
    if "range path.base(s) {" not in ranges or "range xs {" not in ranges:
        raise AssertionError(ranges)

    # Both sides of a diff must use the imported method's declared result count.
    before = "import model\nread(data model.Data) uint!empty:\n a,b=data.read()?\n a+b\n"
    (root / "before.qq").write_text(before, encoding="utf-8")
    (root / "after.qq").write_text(before.replace("a,b", "x,y").replace("a+b", "x+y"), encoding="utf-8")
    delta = run("view", "--style", "go", "--diff", "before.qq", "after.qq")
    for mark, file in (("-", "before.qq"), ("+", "after.qq")):
        go = run("view", "--style", "go", file)
        call = next(line for line in go.splitlines() if "data.read()" in line)
        if mark + call not in delta.splitlines():
            raise AssertionError((delta, call))

    (root / "look.qq").write_text("""struct Reader: flag ?bool
Reader.peek() ?bool: flag
find(r Reader) ?bool: r.peek()
struct Span: len uint
struct Text: len str
struct Wrapped: span Span
struct Leaf: n uint
Leaf.close() {}
struct Owned: leaf Leaf
""", encoding="utf-8")
    source = """import look
mut count=0
struct Leaf: n uint
Leaf.close() uses state: count+=n
enum Item: empty,full(Leaf)
get(r look.Reader) bool uses state:
 use item=Item.full(Leaf{1})
 let a=r.peek() else: return true
 let b=look.find(r) else: return true
 let c=r.flag else: return true
 a&&b&&c
size(arg ?look.Wrapped) uint:
 let row=arg else: return 7
 row.span.len
take(arg ?look.Owned) uint:
 let held=arg else: return 9
 held.leaf.n
"""
    (root / "bound.qq").write_text(source, encoding="utf-8")
    run("check", "bound.qq")
    output = run("view", "--style", "go", "bound.qq")
    # A checked record field can be named len. A nested close keeps its qq scope.
    if any(part not in output for part in ("row := *qq_value", "return row.span.len", "qq |  let held=arg")):
        raise AssertionError(output)
    for name, call in (("a", "r.peek()"), ("b", "look.find(r)"), ("c", "r.flag")):
        pattern = rf"(qq_value\d+) := {re.escape(call)}\s+if \1 == nil \{{\s+return true\s+\}}\s+{name} := \*\1"
        if output.count(call) != 1 or not re.search(pattern, output):
            raise AssertionError(output)

    # The same token names a field, a sequence length and a byte count.
    (root / "lengths.qq").write_text("""import look: Span, Text
struct Wrap<T>: value T
field(x Wrap<Span>) uint: x.value.len
count(x []byte) uint: x.len
bytes(x Text) uint: x.len.len
size<T>(x T) uint: x.len
both(x Span,b []byte) uint: size(x)+size(b)
struct Token: len bool
identity<Token>(v Token) Token: v
inline(s str): identity<str>(s).len
probe(x str, item ?[]byte) uint:
 copy=x
 if x=item: return copy.len+x.len
 copy.len
guard(x ?Span) uint:
 if row=x: return row.len
 0
""", encoding="utf-8")
    run("check", "lengths.qq")
    for style, counted, text in (("go", "uint(len(x))", "uint(len(x.len))"),
                                 ("python", "len(x)", "byte_len(x.len)"),
                                 ("js", "x.length", "byteLength(x.len)")):
        output = run("view", "--style", style, "lengths.qq")
        expected = {"go": ("func inline(s str) uint", "uint(len(identity[str](s)))", "return row.len"),
                    "python": ("byte_len(identity[str](s))", "byte_len(copy) + len(qq_option"),
                    "js": ("byteLength(identity<string>(s))", "byteLength(copy) + x.length")}
        if "qq | size<T>" not in output or any(part not in output for part in expected[style]):
            raise AssertionError(output)
        if any(f"return {expr}" not in output for expr in ("x.value.len", counted, text)):
            raise AssertionError(output)

    (root / "implicit.qq").write_text(CALLER, encoding="utf-8")
    failures = []
    go_loop_buffers(run, root, failures)
    for file in ("local.qq", "caller.qq", "implicit.qq"):
        report = json.loads(run("check", "--no-cache", "--json", file))
        if report.get("ok") is not True:
            raise AssertionError(report)
        for style, expected in EXPECTED.items():
            output = run("view", "--style", style, file)
            missing_guard = style == "go" and output.count("return 0, err") != 3
            if missing_guard or any(part not in output for part in expected):
                failures.append(f"{file} ({style})\n{output}")
    # A parameter hides the peer only in its own function.
    (root / "free.qq").write_text(FREE, encoding="utf-8")
    run("check", "--no-cache", "free.qq")
    output = run("view", "--style", "go", "free.qq")
    if "if err := model.both(1)" not in output or "_, _ = model.both(1)" not in output:
        failures.append(f"implicit peer and local name\n{output}")
    # A local declaration cannot resolve a qualified receiver. One generic
    # loop can be checked both as an iterator and as an indexed collection.
    for file, source, go, python in (
        ("collision.qq", COLLISION, "if _, _, err := box.pair()", "for key, value in box.iter():"),
        ("shadow.qq", SHADOW, "if _, _, err := k.pair()", "for key, value in m:"),
        ("specialized.qq", SPECIALIZED, "a, b, err := box.pair()", "for key, value in entries:"),
        ("mixed.qq", MIXED, "// qq |  for a,b in items:", "# qq |  for a,b in items:"),
    ):
        (root / file).write_text(source, encoding="utf-8")
        if json.loads(run("check", "--no-cache", "--json", file)).get("ok") is not True:
            raise AssertionError(file)
        for style, expected in (("go", go), ("python", python)):
            output = run("view", "--style", style, file)
            if file == "shadow.qq" and style == "go" and "if _, _, err := alias.pair()" not in output:
                failures.append(f"shadowed return type\n{output}")
            if expected not in output:
                failures.append(f"{file} ({style})\n{output}")
    # Check this file on its own. An unrelated unresolved call can trigger
    # a second rendering pass and hide a wrong result count on the first.
    (root / "element.qq").write_text(ELEMENT, encoding="utf-8")
    run("check", "--no-cache", "element.qq")
    output = run("view", "--style", "go", "element.qq")
    if "if err := r.u8()" not in output or "if _, err := input.u8()" not in output:
        failures.append(f"generic element type\n{output}")
    (root / "generic.qq").write_text(GENERIC, encoding="utf-8")
    run("check", "--no-cache", "generic.qq")
    output = run("view", "--style", "go", "generic.qq")
    for signature in (
        "if _, err := box.read(true)", "if _, err := model.pick(x, true)", "_, _ = model.both(1)", "\n\t_ = f(x)",
        "if _, err := g(x)", "if err := stop()", "if _, _, err := pair()",
        "g func(T) (T, error)", "stop func() error", "pair func() (uint, uint, error)",
    ):
        if signature not in output:
            failures.append(f"generic.qq needs {signature}\n{output}")
            break
    # The checked pass sees both the receiver and its final projection at the same position.
    (root / "owned.qq").write_text("struct Leaf: text str\nmut count=0\n"
                                   "Leaf.close() uses state: count+=text.len\n"
                                   'create() Leaf: Leaf{"hello"}\n', encoding="utf-8")
    (root / "fields.qq").write_text("""import owned
struct Reader<T>: read fn() T!empty,split fn() (T,T)!empty
struct Row: text str
struct Page: row Row
project(r Reader<(uint,uint)>,p Page,rows [2][2]str) uint!empty:
 _=r.read()?
 _=r.split()?
 total=0
 for ch in p.row.text: total+=ch as uint
 for ch in rows[0][0]: total+=ch as uint
 total
read<T>(rows T) uint uses state:
 total=0
 for ch in rows[1][0]: total+=ch as uint
 for ch in owned.create().text: total+=ch as uint
 total
call(rows [2][2]str) uint uses state: read(rows)
""", encoding="utf-8")
    run("check", "--no-cache", "fields.qq")
    output = run("view", "--style", "go", "fields.qq")
    for fragment in ("if _, err := r.read()", "if _, _, err := r.split()",
                     "range []byte(p.row.text)", "range []byte(rows[0][0])",
                     "range []byte(rows[1][0])", "range []byte(owned.create().text)"):
        if fragment not in output:
            failures.append(f"fields.qq needs {fragment}\n{output}")
            break
    # A guard can defer rendering a later field until the second pass.
    (root / "later.qq").write_text("struct Text: name str\nstruct Item: len int\n", encoding="utf-8")
    (root / "guarded.qq").write_text("""import std/str
size(s str,t later.Text) uint:
 if off=str.index_of_byte(s,0): return off
 t.name.len
field(s str,i later.Item) int:
 if off=str.index_of_byte(s,0): return off as int
 i.len
""", encoding="utf-8")
    run("check", "guarded.qq")
    for style, unit in (("python", "byte_len"), ("js", "byteLength"), ("go", "len")):
        output = run("view", "--style", style, "guarded.qq")
        if "return i.len" not in output or f"{unit}(t.name)" not in output:
            failures.append(f"Lengths after a guard in {style}\n{output}")
    # Project sources take priority over equally named SDK declarations.
    (root / "map.qq").write_text("new() [2]uint: [3,4]\n", encoding="utf-8")
    (root / "std").mkdir()
    guard_results(run, root, failures, EXPECTED)
    sdk_lengths(run, root, failures, EXPECTED)
    (root / "std/path.qq").write_text("base(s str) [2]uint: [s.len,1]\n", encoding="utf-8")
    # An unrelated loop can request checked types for the whole file.
    for init, source in [("", "path.base(s)"), (" xs=path.base(s)\n", "xs"),
                         (" xs=path.base(s)\n n+=xs[0]\n xs=ys\n", "xs")]:
        (root / "loop.qq").write_text(f"""import std/path
weight(s str,ys [2]uint) uint:
 n=0
{init} for b in {source}: n+=b
 n
""", encoding="utf-8")
        run("check", "--no-cache", "loop.qq")
        loop = run("view", "--style", "go", "loop.qq")
        if f"range {source} {{" not in loop:
            failures.append(f"Project array should keep its element type\n{loop}")
    (root / "std/fs.qq").write_text(REPLACEMENT, encoding="utf-8")
    for file, source, expected in (
        ("peer.qq", PEER, "for i, n := range qmap.new()"),
        ("project.qq", PROJECT, "if _, err := fs.remove(path)"),
    ):
        (root / file).write_text(source, encoding="utf-8")
        run("check", "--no-cache", file)
        output = run("view", "--style", "go", file)
        if expected not in output:
            failures.append(f"{file} needs {expected}\n{output}")
    (root / "std/fs.qq").write_text("remove(path str) (uint,uint)!io: (path.len,path.len)\n", encoding="utf-8")
    for name, code in (
        ("alias", "import std/fs as files\n",),
        ("selected", "import std/fs: remove\n",),
    ):
        prefix = "files." if name == "alias" else ""
        call = f"{prefix}remove(path)"
        text = code + f"clean(path str) uint!io:\n _={call}?\n 0\n"
        (root / "clean.qq").write_text(text, encoding="utf-8")
        run("check", "--no-cache", "clean.qq")
        output = run("view", "--style", "go", "clean.qq")
        if f"if _, _, err := {call}" not in output:
            failures.append(f"{name} should discard both values\n{output}")
    # A selected value with the module name still has its own methods.
    (root / "std/equipment.qq").write_text("""struct File: n uint
mut equipment File
File.read() (uint,uint)!gone: (1,2)
read() void!gone: return
""", encoding="utf-8")
    (root / "device.qq").write_text("""import std/equipment: equipment
run() uint!gone uses state:
 _=equipment.read()?
 0
""", encoding="utf-8")
    run("check", "--no-cache", "device.qq")
    output = run("view", "--style", "go", "device.qq")
    if "if _, _, err := equipment.read()" not in output:
        failures.append(f"selected receiver\n{output}")
    # Both records and tuples can use a numeric selector. Only the callee knows which.
    (root / "callbacks.qq").write_text("""apply(f Fn((uint,uint)) uint) uint: f((1,2))
row(v client.Row,f Fn(client.Row) uint) uint: f(v)
wide(f Fn((uint,uint,(uint,uint))) uint) uint: f((1,2,(3,4)))
borrow(x *(uint,uint),f Fn(*(uint,uint)) uint) uint: f(x)
""", encoding="utf-8")
    (root / "client.qq").write_text("""import callbacks
struct Row: _0 uint
take() uint: callbacks.apply(|input| input.0)
other() uint: callbacks.row(Row{_0=1},|item| item.0)
many() uint: callbacks.wide(|cells| cells.2.1)
read(pair *(uint,uint)) uint: callbacks.borrow(pair,|p| p.0)
""", encoding="utf-8")
    run("check", "--no-cache", "client.qq")
    for style in EXPECTED:
        output = run("view", "--style", style, "client.qq")
        fields = (("input.First", "cells.V3.Second", "p.First") if style == "go" else
                  ("input[0]", "cells[2][1]", "deref(p)[0]"))
        if any(part not in output for part in (*fields, "item._0")):
            failures.append(f"callback selectors ({style})\n{output}")
    # Direct imports can require checked fields even when no call returns an error.
    (root / "std/callbacks.qq").write_text("apply(f Fn((uint,uint)) uint) uint: f((1,2))\n", encoding="utf-8")
    (root / "direct.qq").write_text("""import std/callbacks
run() uint: callbacks.apply(|value| value.0)
""", encoding="utf-8")
    run("check", "--no-cache", "direct.qq")
    output = run("view", "--style", "go", "direct.qq")
    if "value.First" not in output:
        failures.append(f"direct selector\n{output}")
    # Local parameters can require type inference without an import or a free name.
    (root / "bindings.qq").write_text("""apply<T>(x T,f Fn(T) uint) uint: f(x)
read(input (uint,uint)) uint: apply(input,|v| v.0)
take(input ?(uint,uint)) uint:
 if pair=input: return pair.1
 0
parts<T>(x []T) ([]T,bool): (x,true)
pick(ok bool,x []bool) bool:
 items,_=parts<bool>(x)
 out=if ok: ok else: items[0]
 out
""", encoding="utf-8")
    run("check", "--no-cache", "bindings.qq")
    for style in EXPECTED:
        output = run("view", "--style", style, "bindings.qq")
        fields = ("v.First", "pair.Second", "var out bool") if style == "go" else ("v[0]", "[1]")
        if any(part not in output for part in fields):
            failures.append(f"local selectors ({style})\n{output}")
    if failures:
        raise AssertionError("\n".join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-view-checked-") as directory:
        check(args.qq.resolve(), Path(directory))
    print("View preserves method results and loop bindings across module boundaries")


if __name__ == "__main__":
    main()
