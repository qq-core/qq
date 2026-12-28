#!/usr/bin/env python3
"""Check shared descriptor stores through calls and method receivers."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_cutover_gate import ROOT, check


def cases():
    yield "method_wrapper", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
Dst.save(x,y const []byte): put(x)
probe(x,y const []byte):
 d=Dst{s=y}
 d.save(x,y)
""", ()
    yield "explicit_self_receiver", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
Dst.save(x,y const []byte): self.put(x)
probe(x,y const []byte):
 d=Dst{s=y}
 d.save(x,y)
""", ()
    yield "wrapper_chain", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d *Dst,x,y const []byte): d.put(x)
forward(d *Dst,x,y const []byte): save(d,x,y)
probe(x,y const []byte):
 d=Dst{s=y}
 forward(&d,x,y)
""", ()
    yield "wrapper_reads_byte", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d *Dst,x,y const []byte) uint:
 d.put(x)
 y.len
probe(x,y const []byte) uint:
 d=Dst{s=y}
 save(&d,x,y)
""", ()
    yield "wrapper_unused_uint", """struct Dst: s const []uint
Dst.put(v const []uint): s=v
save(d *Dst,x,y const []uint): d.put(x)
probe(x,y const []uint):
 d=Dst{s=y}
 save(&d,x,y)
""", ()
    yield "named_wrapper", """struct Dst: s const []byte
put(value const []byte, d *Dst): d.s=value
save(d *Dst,x,y const []byte): put(d=d value=x)
probe(x,y const []byte):
 d=Dst{s=y}
 save(&d,x,y)
""", ()
    yield "mutable_sibling_backing", """struct Dst: s const []byte, rw []byte
Dst.put(v const []byte) { s=v; rw[0]=0 }
save(d *Dst,x,y const []byte) uint:
 d.put(x)
 y[0] as uint
probe(x const []byte,y []byte) uint:
 d=Dst{s=y,rw=y}
 save(&d,x,y)
""", (("E132", 7, 4), ("E132", 8, 2))
    yield "shared_descriptor_slot", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d *Dst,x const []byte,q const *Dst) uint:
 d.put(x)
 q.s.len
probe(x,y const []byte) uint:
 d=Dst{s=y}
 save(&d,x,&d)
""", (("E132", 8, 2),)
    yield "aliased_forwarded_destinations", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d,e *Dst,x const []byte) uint:
 e.put(x)
 d.s.len
probe(x,y const []byte) uint:
 d=Dst{s=y}
 save(&d,&d,x)
""", (("E132", 8, 2),)
    yield "projected_receiver", """struct Dst: s const []byte, rw []byte
Dst.put(v const []byte) { s=v; rw[0]=0 }
struct Outer: d *Dst, alias const []byte
save(o *Outer,x,y const []byte) uint:
 o.d.put(x)
 y.len
probe(x const []byte,y []byte) uint:
 d=Dst{s=y,rw=y}
 o=Outer{d=&d,alias=y}
 save(&o,x,y)
""", (("E132", 8, 4), ("E132", 9, 4), ("E132", 10, 2))
    yield "enum_receiver_forwarder", """enum Tag: first, second
struct Dst: s const []byte
Dst.put(v const []byte): s=v
Tag.save(d *Dst,x,y const []byte): d.put(x)
probe(tag Tag,x,y const []byte):
 d=Dst{s=y}
 tag.save(&d,x,y)
""", (("E132", 7, 2),)
    yield "overlap_call", """struct Counter: n uint
write(x *Counter,y const *Counter): x.n=y.n+1
check(x *Counter): write(x,x)
""", (("E132", 3, 20),)
    yield "overlap_method", """struct Counter: n uint
Counter.write(y const *Counter): n=y.n+1
check(x *Counter): x.write(x)
""", (("E132", 3, 20),)
    yield "forwarded_return_view", """struct Dst: s const []uint
Dst.put(v const []uint): s=v
save(d *Dst,x,y const []uint) const []uint:
 d.put(x)
 y
probe(x const []uint) const []uint:
 d=Dst{s=x}
 data uint[2]=[3,5]
 save(&d,x,data[:])
""", (("E132", 9, 2), ("E122", 6, 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    compilers = args.stage0.resolve(), args.selfhost.resolve()
    if compilers[0].samefile(compilers[1]):
        parser.error("Stage 0 and Selfhost must be distinct binaries")
    passed = total = 0
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_forwarded_store_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            first, second = (check(binary, path) for binary in compilers)
            if first != second or first[1] or first[0] != Counter(expected):
                print("FAIL", name, first[:2], second[:2], "expected", expected)
                continue
            passed += 1
    print(f"Forwarded record stores passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
