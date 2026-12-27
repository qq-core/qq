#!/usr/bin/env python3
"""Check open interface parameters and known inline vtable dispatch."""
import argparse
from collections import Counter
import tempfile
from pathlib import Path

from safety_cfg_parity import compare, run

ROOT = Path(__file__).resolve().parents[1]


def cases():
    iface = """iface Worker:
 act(b *str.Buf) uint uses mem
struct Reader: n uint
Reader.act(b *str.Buf) uint uses mem: b.len + n
"""
    yield "parameter", ("E122", "E130"), f"""import std/str
{iface}f(w Worker) uint uses alloc:
 b=str.buf_from("parameter")
 view=b.as_str()
 _=w.act(&b)
 view.len
"""
    yield "parameter_alias", ("E122", "E130"), f"""import std/str
{iface}f(w Worker) uint uses alloc:
 b=str.buf_from("alias")
 view=b.as_str()
 copy=w
 _=copy.act(&b)
 view.len
"""
    yield "mixed_branch", ("E122", "E130"), f"""import std/str
{iface}f(flag bool, w Worker) uint uses alloc:
 b=str.buf_from("branch")
 view=b.as_str()
 r=Reader{{1}}
 worker Worker=if flag: (&r as Worker) else: w
 _=worker.act(&b)
 view.len
"""
    yield "boxed_receiver", (), f"""import std/str
{iface}struct Writer: n uint
Writer.act(b *str.Buf) uint uses mem:
 b.push("x")
 b.len + n
f() uint uses alloc:
 b=str.buf_from("boxed")
 view=b.as_str()
 r=Reader{{1}}
 _=(&r as Worker).act(&b)
 view.len
"""
    yield "open_callback", ("E130",), """import std/str
iface Runner:
 run(cb Fn() uint uses alloc) uint uses alloc
struct LocalRunner: n uint
LocalRunner.run(cb Fn() uint uses alloc) uint uses alloc: cb()
f(r Runner) uint uses alloc:
 b=str.buf_from("callback")
 view=b.as_str()
 _=r.run(|| { b.push("x"); 0 })
 view.len
"""


def scalar_globals():
    walk = """mut count=0
walk(visit Fn(str) bool) bool:
 bytes byte[1]=[65]
 name=bytes as str
 visit(name)
"""
    reader = "read() bool: walk(|s| s.len>0)\n"
    yield "scalar_reader", True, (), walk + reader
    yield "deferred_capture", False, ("E122",), walk + """write(out *str) bool: walk(|s| { save(out,s); true })
save(out *str,s str): defer { *out=s }
"""
    yield "scalar_comparator", True, (), """mut count=0
compare(x const *half, cmp Fn(const *half,const *half) int) int: cmp(x,x)
check() int:
 x half=1
 compare(&x,|a,b| (*a as int)-(*b as int))
"""
    yield "captured_limit", True, (), walk + "read(limit uint) bool: walk(|s| s.len<=limit)\n"
    yield "captured_comparator", True, (), """mut count=0
struct Entry: off,len uint
compare(cb Fn(const *Entry) uint) uint:
 row=Entry{0,1}
 cb(&row)
read(names str,start uint) uint: compare(|e| names[start+e.off..start+e.off+e.len].len)
"""
    yield "owned_record", True, (), """import std/str
mut count=0
struct Entry: name str.Buf
Entry.close() uses alloc: name.close()
compare(cb Fn(const *Entry) uint) uint uses alloc:
 row=Entry{str.buf_from("a")}
 cb(&row)
read() uint uses alloc: compare(|e| e.name.as_str().len)
"""
    yield "captured_slice", True, (), """mut count=0
walk(cb Fn(const []byte) uint) uint:
 data byte[2]=[1,2]
 cb(data[..])
read(offset uint) uint: walk(|v| v.len+offset)
"""
    yield "owned_forward", True, (), walk + """struct Row: n uint
forward(cb Fn(Row) bool) bool: walk(|s| cb(Row{s.len}))
"""
    allocated = walk.replace("bool) bool:", "bool uses alloc) bool uses alloc:")
    yield "owned_buffer", True, (), "import std/str\n" + allocated + """read() bool uses alloc:
 pool=str.buf_from("")
 walk(|s| { pool.push(s); true })
"""
    for name, store in (("rebind", "kept=|| s.len>0"), ("deferred_rebind", "defer { kept=|| s.len>0 }")):
        yield name, False, ("E122",), walk + f"""f(kept Fn() bool) bool:
 _=walk(|s| {{ {store}; true }})
 kept()
"""
    yield "callback_result", False, ("E122",), walk + """save(out *str,s str) bool:
 defer { *out=s }
 true
write(dst Fn() *str) bool: walk(|s| save(dst(),s))
"""
    yield "captured_field", False, ("E130",), """struct Row: x const *uint
apply(x const *Row,cb Fn(const *Row) uint) uint:
 v=x.x
 _=cb(x)
 *v
f() uint:
 n uint=1
 r=Row{&n}
 cb Fn(const *Row) uint=|a| { n++; *a.x }
 apply(&r,cb)
"""
    yield "deferred_view", False, ("E122",), """mut count=0
struct Row: n byte
walk(cb Fn(const *Row) bool) bool:
 row=Row{65}
 cb(&row)
view(q const *Row) str: trust { (&q.n)[..1] as str }
f() uint:
 kept=""
 _=walk(|p| { defer { kept=view(p) }; true })
 kept.len
"""
    yield "counter", True, (), walk + """read() uint:
 n=0
 _=walk(|s| { n+=s.len; true })
 n
"""
    for name, value in (("address", "p as uint"), ("via_helper", "bits(p)")):
        yield name, True, ("E122",), f"""mut count=0
walk(visit Fn(const *uint) bool) bool:
 n uint=1
 visit(&n)
bits(p const *uint) uint: p as uint
read() uint:
 saved=0
 _=walk(|p| {{ defer {{ saved={value} }}; true }})
 saved
"""
    yield "import_reader", True, (), "import std/fs\nmut spare uint\ncount() uint: 0\n"
    yield "unknown_target", False, ("E122",), walk
    yield "reference_global", True, ("E122",), 'mut saved=""\n' + walk + reader
    for effect in ("mem", "state"):
        call = walk.replace("bool) bool:", f"bool uses {effect}) bool uses {effect}:")
        yield effect, True, ("E122",), call + reader.replace("bool:", f"bool uses {effect}:")
    yield "capture_store", False, ("E122",), walk + reader + """write(out *str) bool: walk(|s| { save(out,s); true })
save(out *str,s str): *out=s
"""
    yield "forwarded", True, ("E122",), walk + """forward(cb Fn(str) bool) bool: walk(|s| cb(s))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = (args.stage0.resolve(), args.selfhost.resolve())
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_open_world_", dir=ROOT / "target") as tmp:
        path = Path(tmp) / "main.qq"
        interfaces = ((name, not expected and name != "boxed_receiver", expected, source)
                      for name, expected, source in cases())
        for name, ordinary_ok, expected, source in (*interfaces, *scalar_globals()):
            path.write_text(source)
            pair = [run(binary, "main.qq", ordinary_ok, cwd=tmp)[0] for binary in binaries]
            compare(*pair)
            actual = Counter(row["code"] for row in pair[0]["findings"])
            assert actual == Counter(expected), (name, actual, expected)


if __name__ == "__main__":
    main()
