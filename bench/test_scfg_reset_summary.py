#!/usr/bin/env python3
"""Check owner replacement summaries and the loans they still invalidate."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import invoke
from safety_cfg_parity import ROOT


GROW = """import std/vec
make(n uint) vec.Vec<uint> uses alloc: vec.zeros<uint>(n)
reset(old *vec.Vec<uint>) uses alloc:
 old.close()
 table=make(3)
 for i..3:
  j=i
  table[j]=j+1
 *old=table
read() uint uses alloc:
 table=vec.new<uint>()
 reset(&table)
 table[0]
"""


RESET_OPTIONAL = """struct Leaf: n uint
Leaf.close(): n=0
struct Box: item ?Leaf
reset(dst *?Leaf, flag bool) !bad:
 if flag: fail bad
 next=Leaf{2}
 drop_val(dst)
 *dst=next
relay(dst *Box, flag bool) !bad: reset(&dst.item,flag)?
run(flag bool) !bad:
 box=Box{item=Leaf{1}}
 relay(&box,flag)?
 relay(&box,flag) !_: _=flag
 relay(&box,flag)?
"""


def cases():
    yield "optional_lift", RESET_OPTIONAL, ()
    yield "optional_clear", RESET_OPTIONAL.replace(" next=Leaf{2}\n", "").replace("*dst=next", "*dst=none"), ()
    yield "loop", GROW, ()
    yield "conditional_call", """import std/vec
reset(old *vec.Vec<uint>) uses alloc:
 old.close()
 *old=vec.zeros<uint>(1)
grow(old *vec.Vec<uint>,b bool) uses alloc: if b: reset(old)
read(b bool) uint uses alloc:
 table=vec.new<uint>()
 grow(&table,b)
 table.len
""", ()
    stale = GROW.replace("table=vec.new<uint>()", "table=make(1)\n before=table[..]")
    yield "old_view", stale.replace(" table[0]\n", " before[0]\n"), (("E130", 14, 2),)
    exits = GROW.replace("reset(old *vec.Vec<uint>)", "reset(old *vec.Vec<uint>,stop uint)")
    exits = exits.replace("  j=i", "  if i==stop: return\n  j=i").replace("reset(&table)", "reset(&table,1)")
    yield "loop_exit", exits, (("E123", 13, 2), ("E123", 14, 2))
    yield "fallible_value", """import std/vec
make(flag bool) vec.Vec<uint>!bad uses alloc:
 if flag: fail bad
 vec.zeros<uint>(1)
reset(old *vec.Vec<uint>,flag bool) !bad uses alloc:
 old.close()
 *old=make(flag)?
read(flag bool) uint uses alloc:
 table=vec.zeros<uint>(1)
 reset(&table,flag) !bad: return table.len
 table.len
""", (("E123", 10, 2), ("E123", 10, 34), ("E123", 11, 2))
    yield "rebound_pointer", """import std/vec
reset(old,other *vec.Vec<uint>) uses alloc:
 old.close()
 old=other
 *old=vec.zeros<uint>(1)
read() uint uses alloc:
 first=vec.zeros<uint>(1)
 second=vec.zeros<uint>(1)
 reset(&first,&second)
 first.len
""", (("E123", 5, 2), ("E123", 9, 2), ("E123", 10, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")

    failures = []
    total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_reset_") as tmp:
        directory = Path(tmp)
        for name, text, expected in cases():
            total += 1
            fixture = directory / f"{name}.qq"
            fixture.write_text(text)
            case = Case(name, "temporal", "check", "pass" if not expected else "err:" + expected[0][0], text)
            for binary in binaries:
                rows, cover, rc = invoke(binary, case, fixture.name, directory, ROOT, (), 60, require_solver_work=True)
                actual = tuple(sorted((row["code"], row["line"], row["col"]) for row in rows
                                      if Path(row["file"]).name == fixture.name))
                if actual != expected or len(rows) != len(expected) or rc != int(bool(expected)) or not cover["frontend_ok"]:
                    failures.append((name, str(binary), actual, expected, rc))
    if failures:
        for failure in failures:
            print(*failure)
        raise SystemExit(1)
    print(f"Owner replacement summaries passed {total}/{total} paired cases")


if __name__ == "__main__":
    main()
