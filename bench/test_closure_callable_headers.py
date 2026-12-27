#!/usr/bin/env python3
"""Check callback types at the end of closure parameter lists."""

import argparse
import json
from pathlib import Path
import tempfile

from callable_execution import run


RUNTIME = """type Read=bad|retry
type Larger=Read|extra
read(n uint) uint!Read:
 if n==0: fail bad
 if n==1: fail retry
 n+1
main() uses alloc panic:
 offset=3
 braced=move |p fn(uint) uint!Larger-extra| {
  (p(4) !_: 100)+offset
 }
 scoped=|p fn(uint) uint!bad|retry|:
  p(0) catch { bad: 7; retry: 8 }
 indented=move |p: fn(uint) uint!Read|:
  (p(1) !_: 10)+offset
 assert(braced(read)==8)
 assert(scoped(read)==7)
 assert(indented(read)==13)
"""

CONTRACTS = """import lib
struct Pair<T,U>: a T,b U
struct Box<T>: item T
main() uses alloc:
 typed=move |p OwnedFn() uint!bad(byte)|retry uses io,q (OwnedFn() uint!{})| { _=p; _=q }
 open=move |p,q OwnedFn() uint!|:
  _=p
  _=q
 qualified=move |p fn() uint!lib.Read| { _=p }
 scoped=move |p Fn() Box<Pair<uint,byte>>!stop| { _=p }
 _=typed
 _=open
 _=qualified
 _=scoped
"""

# A function named Fn is a value in these comma-free argument lists.
CONTEXTUAL = """Fn() uint: 4
scoped(mask,value uint,choose bool,tail Fn(uint) uint) uint:
 if choose: return mask+value+tail(8)
 mask+value
owned(mask,value uint,choose bool,tail OwnedFn(uint) uint) uint uses alloc:
 if choose: return mask+value+tail(8)
 mask+value
main() uses alloc panic:
 move=1
 x=2
 ready=false
 assert(scoped(move | x Fn() !ready tail: |n| { n+1 })==16)
 assert(owned(move | x Fn() !ready tail: move |n| { n+1 })==16)
"""


def verify(exe, folder):
    source = folder / "main.qq"
    for program, execute in ((RUNTIME, True), (CONTRACTS, False), (CONTEXTUAL, True)):
        source.write_text(program, encoding="utf-8")
        row = json.loads(run(exe, source, "check", "--json").stdout)
        assert row["ok"] is True, (exe, program, row)
        if execute:
            run(exe, source, "run", "-t", "native")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qqc", type=Path, required=True)
    ap.add_argument("--qq", type=Path, required=True)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-closure-callable-") as tmp:
        folder = Path(tmp)
        (folder / "lib.qq").write_text("pub type Read=stop|wait\n", encoding="utf-8")
        for exe in (args.qqc, args.qq):
            verify(exe.resolve(), folder)
    print("PASS: callable closure headers and contextual move calls")


if __name__ == "__main__":
    main()
