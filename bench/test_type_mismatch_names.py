#!/usr/bin/env python3
"""Check type mismatch names and written call context."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PEER = """struct Code: value uint
enum Kind: One
struct Holder<T>: item T
struct Other: value uint
inspect(x Code): _=x
"""

CASES = (
    ("struct Code: value uint\nforward(x peer.Code) Code: x", "main.Code", "peer.Code"),
    ("enum Kind: One\nforward(x peer.Kind) Kind: x", "main.Kind", "peer.Kind"),
    ("struct Holder<T>: item T\nforward(x peer.Holder<uint>) Holder<uint>: x", "main.Holder<uint>", "peer.Holder<uint>"),
    ("""struct Code: value uint
struct Holder<T>: item T
forward(x Holder<peer.Code>) Holder<Code>: x""",
     "main.Holder<main.Code>", "main.Holder<peer.Code>"),
    ("""struct Code: value uint
receive(f Fn(Code) uint): _=f
forward(f Fn(peer.Code) uint): receive(f)""",
     "Fn(main.Code) uint", "Fn(peer.Code) uint", "receive"),
    ("struct Code: value uint\nforward(x Code): peer.inspect(x)", "peer.Code", "main.Code", "peer.inspect"),
    ("enum Choice: Value(n uint)\nmake(b bool) Choice: .Value(b)", "uint", "bool", ".Value"),
    ("iface Reader: read() uint\ntake(x Reader): _=x\nforward(): take(true)", "Reader", "bool", "take"),
    ("""struct Probe: x uint
Probe.pick(first bool,second uint,extra uint=4) uint:
    _=first
    x+second+extra
forward(p *Probe,b bool) uint: p.pick(second=b,first=true)""", "uint", "bool", "p.pick"),
    (
        "make():\n offset=1\n move |x uint| { x+offset }\nf() uint: make()(true)",
        "uint", "bool", "owned closure",
    ),
    ("struct Code: value uint\nforward(x peer.Other) Code: x", "Code", "Other"),
)


def diagnostics(compiler, source, *, ok=False):
    result = subprocess.run([str(compiler), "check", "--json", source.name], cwd=source.parent,
                            capture_output=True, text=True, timeout=20, check=False)
    if result.returncode != int(not ok) or result.stderr:
        raise AssertionError((compiler, source.read_text(), result))
    row = json.loads(result.stdout)
    if row["ok"] is not ok:
        raise AssertionError((compiler, row))
    return [(d["code"], d["line"], d["col"], d["msg"]) for d in row.get("errors", ())]


def check_local_borrow(compiler, source):
    program = """struct Bundle: length uint
Bundle.close(): _=length
struct Audit: bundle ?Bundle
encode(b const *Bundle) uint: b.length
size(a const *Audit) uint:
 if bnd=a.bundle: return encode(bnd)
 0
"""
    source.write_text(program, encoding="utf-8")
    errors = diagnostics(compiler, source)
    expected = "argument 1 of 'encode' expects 'const *Bundle', got 'Bundle' (pass '&bnd' to borrow it)"
    if [row[0] for row in errors] != ["E116", "E123"] or errors[0][1:] != (6, 33, expected):
        raise AssertionError((compiler, errors, expected))
    source.write_text(program.replace("encode(bnd)", "encode(&bnd)"), encoding="utf-8")
    if diagnostics(compiler, source, ok=True):
        raise AssertionError(compiler)

    # A call result or implicit field has no local name. Do not suggest escaping borrows.
    program = """struct Probe: value uint
read(n const *uint) uint: *n
make() uint: 1
Probe.run() uint: read(value)
probe() uint: read(make())
indirect(cb fn(const *uint), x uint): cb(x)
keep(p const *uint) const *uint: p
escape(x uint) const *uint: keep(x)
mut saved ?const *uint=none
save(p const *uint) uses state: saved=p
store(x uint) uses state: save(x)
"""
    source.write_text(program, encoding="utf-8")
    errors = diagnostics(compiler, source)
    plain = "argument 1 of 'read' expects 'const *uint', got 'uint'"
    expected_errors = [("E116", line, plain.replace("'read'", f"'{label}'"))
                       for line, label in ((4, "read"), (5, "read"), (6, "cb"), (8, "keep"), (11, "save"))]
    if [(code, line, msg) for code, line, _, msg in errors] != expected_errors:
        raise AssertionError((compiler, errors))

    # Taking a forwarded callback's address changes its inferred effects.
    source.write_text("""read(p const *Fn() uint uses io) uint: 1
probe(cb Fn() uint uses io) uint uses ..cb: read(cb)
main() uint: probe(|| 0)
""", encoding="utf-8")
    errors = diagnostics(compiler, source)
    expect = "argument 1 of 'read' expects 'const *Fn() uint uses io', got 'Fn() uint uses io'"
    if errors != [("E116", 2, 50, expect)]:
        raise AssertionError((compiler, errors))

    # Even a scalar result can come from a callback that stores the pointer.
    program = r"""struct Item: cb fn(const *Item) uint
relay(p const *Item) uint: p.cb(p)
run(x Item) uint: relay(x)
read(p const *uint) uint: *p
size<T>(x T) uint: read(x)
one(x uint) uint: size(x)
two(p const *uint) uint: size(p)
struct Mixed: a uint,b const *uint
probe(m Mixed):
 for f in Mixed.fields:
  x=f.get(m)
  _=read(x)
property(x uint) uint:
 _=uint.size
 read(x)
show(x uint) uses alloc:
 use out = f"{\"a\".len + read(x)}"
"""
    source.write_text(program, encoding="utf-8")
    errors = diagnostics(compiler, source)
    if sorted(errors) != [
        ("E116", 3, 25, "argument 1 of 'relay' expects 'const *Item', got 'Item'"),
        ("E116", 5, 25, plain), ("E116", 12, 10, plain),
        ("E116", 15, 7, plain + " (pass '&x' to borrow it)"),
        ("E116", 17, 32, plain + " (pass '&x' to borrow it)"),
    ]:
        raise AssertionError((compiler, errors))


def check_scalar_read(compiler, source):
    program = "twice(x uint) uint: x+x\nprobe(p const *uint) uint: twice(p)\n"
    source.write_text(program, encoding="utf-8")
    expected = "argument 1 of 'twice' expects 'uint', got 'const *uint' (pass '*p' to read the value)"
    errors = diagnostics(compiler, source)
    if len(errors) != 1 or errors[0][0] != "E116" or errors[0][3] != expected:
        raise AssertionError((compiler, errors))
    for flags in ((), ("--compact",)):
        result = subprocess.run([compiler, "check", *flags, source.name], cwd=source.parent,
                                capture_output=True, text=True, timeout=20)
        if result.returncode != 1 or expected not in result.stderr + result.stdout:
            raise AssertionError((compiler, flags, result))
    source.write_text("""twice(x uint) uint: x+x
wide(p const *byte) uint: twice(p)
indirect(cb fn(uint) uint,p const *uint) uint: cb(p)
raw(p const *uint) uint uses mem: twice(p)
""", encoding="utf-8")
    errors = diagnostics(compiler, source)
    if [code for code, *_ in errors] != ["E116"] * 3 or any("pass '*p'" in row[3] for row in errors):
        raise AssertionError((compiler, errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-type-mismatch-") as tmp:
        path = Path(tmp)
        source = path / "main.qq"
        (path / "peer.qq").write_text(PEER, encoding="utf-8")
        for compiler in compilers:
            check_local_borrow(compiler, source)
            check_scalar_read(compiler, source)
        for program, expected, actual, *callee in CASES:
            source.write_text("import peer\n" + program + "\n", encoding="utf-8")
            results = [diagnostics(compiler, source) for compiler in compilers]
            errors = results[0]
            if errors != results[1] or len(errors) != 1 or errors[0][0] != "E116":
                raise AssertionError((program, results))
            message = errors[0][3]
            wrong_site = callee and not message.startswith(f"argument 1 of '{callee[0]}' expects ")
            if wrong_site or f"'{expected}', got '{actual}'" not in message:
                raise AssertionError((program, errors))
    print(f"Type mismatch names agree in {len(CASES)} cases plus local borrow checks")


if __name__ == "__main__":
    main()
