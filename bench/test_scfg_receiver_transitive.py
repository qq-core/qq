#!/usr/bin/env python3
"""Check receiver alias traversal beyond the previous two-hop bound."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import GateError, check_report, fixture_errors
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import GateError, check_report, fixture_errors
    from scfg_test_args import parse_compilers

ROOT = Path(__file__).resolve().parents[1]
SOURCE = '''import std/str
struct H: p *str.Buf
direct() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 h=H{&b}
 h.p.push("grow")
 v.len
one_hop() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 h=H{&b}
 p=&h
 (*p).p.push("grow")
 v.len
two_hop() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 h=H{&b}
 p=&h
 q=&p
 (**q).p.push("grow")
 v.len
two_hop_close() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 h=H{&b}
 p=&h
 q=&p
 (**q).p.close()
 v.len
iface Getter: get() *str.Buf
struct Entry: item str.Buf
Entry.get() *str.Buf: &item
update(g Getter) uses alloc: g.get().push("grow")
forward(g Getter) uses alloc: update(g)
interface_field() uint uses alloc:
 a=Entry{str.buf_from("a")}
 b=Entry{str.buf_from("b")}
 x=a.item.as_str()
 y=b.item.as_str()
 forward(&a as Getter)
 n=y.len
 x.len+n
struct Word: n uint
Word.as_ptr() *uint: &n
struct Slot: val Word
struct Table: slots *Slot
Table.entry(i uint) *uint: trust { sp=slots+i*Slot.size; sp.val.as_ptr() }
choose(p *Slot,b bool) *uint:
 local Slot
 sp=p
 if b: sp=&local
 sp.val.as_ptr()
struct Raw: p *byte, len, tag uint
Raw.close(): _=len
Raw.view() const *byte: p
Raw.shrink(): len=0
Raw.label(): tag=0
metadata() byte:
 x byte=65
 r=Raw{&x,1,1}
 v=r.view()
 r.shrink()
 *v
unrelated() byte:
 x byte=65
 r=Raw{&x,1,1}
 v=r.view()
 r.label()
 *v
struct Pair: left,right *str.Buf
struct Links: name str, direct *Pair, maybe ?*Pair
first(o Links) str: o.direct.left.as_str()
second(o Links) str: if p=o.maybe: p.right.as_str() else: o.name
name(o Links) str: o.name
copied() uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 c=str.buf_from("c")
 d=str.buf_from("d")
 x=Pair{&a,&c}
 y=Pair{&d,&b}
 o=Links{"label",&x,&y}
 u=first(o)
 v=second(o)
 t=name(o)
 c.reserve(1024)
 d.reserve(1024)
 n=u.len+v.len
 a.reserve(1024)
 m=u.len
 k=v.len
 b.reserve(1024)
 n+m+k+t.len+v.len
struct Node: item *str.Buf
struct Link: node *Node
struct Tree: left,right *Link
struct Inline: left,right Link
struct Named: name str, direct *Node
walk(t Tree) str: t.left.node.item.as_str()
inline_view(t Inline) str: t.right.node.item.as_str()
pick(i uint,n *Node) str: n.item.as_str()
mixed(o Named,f bool) str: if f: o.name else: pick(0,o.direct)
deep(f bool) uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 c=str.buf_from("c")
 x=Node{&a}
 y=Node{&b}
 z=Node{&c}
 l=Link{&x}
 r=Link{&y}
 spare=Link{&z}
 u=walk(Tree{&l,&spare})
 v=inline_view(Inline{spare,r})
 w=mixed(Named{"name",&z},f)
 c.reserve(1024)
 n=u.len+v.len
 j=w.len
 a.reserve(1024)
 k=u.len
 m=v.len
 b.reserve(1024)
 n+j+k+m+v.len
'''


def run(binary: Path, source: Path) -> tuple[tuple[str, int], ...]:
    result = subprocess.run(
        [str(binary), "check", "--json", "--safety-cfg-cutover", str(source.relative_to(ROOT))],
        cwd=ROOT,
        env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        timeout=60,
        text=True,
        capture_output=True,
    )
    data = json.loads(result.stdout)
    check_report(data, result.returncode, require_solver_work=True)
    if result.returncode != 1 or not data["safety_cfg_cutover"]["frontend_ok"]:
        raise GateError(f"{binary} did not report the expected rejection after SCFG analysis")
    return tuple(sorted((row["code"], row["line"]) for row in fixture_errors(data, source, ROOT)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_receiver_transitive_", dir=ROOT / "target") as directory:
        source = Path(directory) / "receiver_transitive.qq"
        source.write_text(SOURCE)
        expected = (("E122", 50), ("E130", 8), ("E130", 15), ("E130", 23), ("E130", 31), ("E130", 44), ("E130", 65))
        expected += (("E130", 92), ("E130", 95))
        expected += (("E130", 120), ("E130", 122), ("E130", 125))
        for binary in binaries:
            rows = run(binary, source)
            if rows != expected:
                raise GateError(f"{binary} produced {rows}, expected {expected}")
    print(f"Transitive receiver aliases 15/15 {mode} cases passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
