#!/usr/bin/env python3
"""Check that opening a generic record preserves the pointee's indexing rules."""
import argparse
from pathlib import Path
import tempfile

from test_pkg_unsafe_policy import Project, ROOT


MANIFEST = 'name="client"\n[deps]\ncalc="1.0.0"\n'
GRANT = '[allow-unsafe]\ncalc=["mem"]\n'
DENIAL = ("[allow-unsafe]", "calc", "mem", "_read")


def bounded(p):
    dep = p.package("calc", """import std/vec as arrays
import std/str: Buf
struct View<I,T>: id I, items const *T
from_parameter(use v const *View<uint,arrays.Vec<uint>>) uint: items[0]
from_binding(p const *arrays.Vec<uint>) uint:
 v View<uint,arrays.Vec<uint>> = .{0,p}
 with v
 items[..1].len
from_literal(p const *arrays.Vec<uint>) uint:
 with View<uint,arrays.Vec<uint>>{0,p}
 items[0]
from_buffer(use v View<uint,Buf>) byte: items[0]
from_prelude<T>(use v View<uint,Vec<T>>) uint: items[..1].len
""")
    # The package's source inventory also scans files that the app never loads.
    (dep / "src/other.qq").write_text("""import std/str.*
struct View<T>: items const *T
other(use v View<Buf>) uint: items[..1].len
""")
    (p.src / "main.qq").write_text("""import std/vec
import std/str
import calc
main() uses alloc:
 v=vec.new<uint>()
 v.push(7)
 b=str.buf_from("q")
 a=calc.View<uint,vec.Vec<uint>>{0,&v}
 assert(calc.from_parameter(&a)==7)
 assert(calc.from_binding(&v)==1)
 assert(calc.from_literal(&v)==7)
 assert(calc.from_buffer(calc.View<uint,str.Buf>{0,&b})=='q')
 assert(calc.from_prelude<uint>(a)==1)
""")
    p.doc.write_text(MANIFEST)
    p.run("sync", "--allow-effects=pure")
    p.both()
    assert p.run("pkg-audit") == []


def raw(p):
    # A local Buf is an ordinary record and has no bounded indexing through a pointer.
    dep = p.package("calc", """struct Buf: value uint
struct View<T>: items const *T
_read(use v View<Buf>) uint: items[0].value
answer() uint: 7
""")
    manifest = 'name="client"\n[deps]\ncalc={path="../registry/dist/calc"}\n'
    app = p.src / "main.qq"
    app.write_text("import calc\nmain() uint: calc.answer()\n")
    p.doc.write_text(manifest + GRANT)
    p.run("sync", "--allow-effects=pure", fail=("effect_denied", "mem"))
    p.run("sync")
    p.both()
    assert p.run("pkg-audit") == []
    p.doc.write_text(manifest)
    p.both(*DENIAL)
    with (dep / "src/lib.qq").open("a") as f:
        f.write("read(v View<Buf>) uint uses mem: _read(v)\n")
    app.write_text("""import calc
main() uint uses mem:
 row=calc.Buf{7}
 calc.read(calc.View<calc.Buf>{&row})
""")
    p.doc.write_text(manifest + GRANT)
    p.run("sync")
    assert p.run("pkg-audit") == [{"package": "calc", "capability": "mem", "required_by": [
        {"function": "calc._read", "file": "src/lib.qq", "line": 3},
    ]}]
    p.both()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    for check in bounded, raw:
        with tempfile.TemporaryDirectory(prefix="qq-pkg-container-") as base:
            check(Project(Path(base), str(args.qq.resolve()), str(args.qqc.resolve())))
    print("PASS package grants and audit for opened generic container fields")


if __name__ == "__main__":
    main()
