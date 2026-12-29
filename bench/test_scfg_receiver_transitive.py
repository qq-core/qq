#!/usr/bin/env python3
"""Check receiver alias traversal beyond the previous two-hop bound."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import GateError, check_report
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import GateError, check_report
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
    local = []
    for error in data.get("errors", []):
        path = Path(error["file"])
        if not path.is_absolute():
            path = ROOT / path
        if path.resolve() == source.resolve():
            local.append((error["code"], error["line"]))
    return tuple(sorted(local))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_receiver_transitive_", dir=ROOT / "target") as directory:
        source = Path(directory) / "receiver_transitive.qq"
        source.write_text(SOURCE)
        expected = (("E122", 50), ("E130", 8), ("E130", 15), ("E130", 23), ("E130", 31), ("E130", 44), ("E130", 65))
        for binary in binaries:
            rows = run(binary, source)
            if rows != expected:
                raise GateError(f"{binary} produced {rows}, expected {expected}")
    print(f"Transitive receiver aliases 9/9 {mode} cases passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
