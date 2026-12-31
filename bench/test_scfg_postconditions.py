# SPDX-License-Identifier: Apache-2.0
"""Check postconditions between result evaluation and function cleanup."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from scfg_test_args import parse_compilers
from test_scfg_pointer_identity import check


SOURCE = """import std/str
import vec
consume(buf str.Buf) uses alloc: buf.close()
finish(buf str.Buf) uses alloc ens buf.len==0:
 consume(buf)
handoff(buf str.Buf) str.Buf uses alloc ens buf.len==0:
 buf
branch(buf str.Buf,fast bool) uint uses alloc ens buf.len==0:
 consume(buf)
 if fast: 1 else: 2
select(buf str.Buf,fast bool) uint uses alloc ens buf.len==0:
 consume(buf)
 match fast:
  true: 1
  false: 2
passed(buf str.Buf,ok bool) uint uses alloc ens buf.len==0:
 consume(buf)
 ok else return 42
 buf=str.buf_new()
 4
propagate(buf str.Buf,value ?uint) ?uint uses alloc ens buf.len==0:
 consume(buf)
 k=value?
 buf=str.buf_new()
 k
changed(data *Vec<int>) uses alloc ens seen.len>0:
 seen=(*data)[..]
 data.close()
 return
fallthrough(data *Vec<int>) uses alloc ens seen.len>0:
 seen=(*data)[..]
 data.close()
delayed(data *Vec<int>) uses alloc ens seen.len>0:
 seen=(*data)[..]
 defer data.close()
errorOnly(data *Vec<int>,stop bool)!Halt uses alloc ens seen.len>0:
 seen=(*data)[..]
 if stop:
  data.close()
  fail Halt
identity(buf str.Buf) str.Buf uses alloc ens ret.len>0:
 buf
recover(data *Vec<int>,safe []int,key ?uint) ?uint uses alloc ens v.len>0:
 v=(*data)[..]
 data.close()
 value=key?
 v=safe
 value
trustTail(buf str.Buf) uint uses alloc ens buf.len==0:
 consume(buf)
 trust: 2
inner(buf str.Buf) uint uses alloc ens buf.len==0:
 consume(buf)
 trust: return 1
guarded(buf str.Buf,b bool) uint uses alloc ens buf.len==0:
 consume(buf)
 trust:
  trust:
   b else return 2
 buf=str.buf_new()
 1
conditional(data *Vec<int>,flag bool,other []int) uint uses alloc ens seen.len>0:
 seen=(*data)[..]
 data.close()
 trust:
  if flag: return 2
 seen=other
 1
empty(buf str.Buf,v ?uint) ?uint uses alloc ens buf.len==0:
 consume(buf)
 trust:
  k=v?
 buf=str.buf_new()
 1
main() int: 0
"""

# Each diagnostic identifies the predicate, mutation and optional view binding.
EXPECTED = [
    ("E123", (4, 36), (5, 10), None),
    ("E123", (6, 45), (7, 2), None),
    ("E123", (8, 51), (9, 10), None),
    ("E123", (11, 51), (12, 10), None),
    ("E123", (16, 49), (17, 10), None),
    ("E123", (21, 57), (22, 10), None),
    ("E130", (26, 40), (28, 2), (27, 7)),
    ("E130", (30, 44), (32, 2), (31, 7)),
    ("E130", (43, 67), (45, 2), (44, 4)),
    ("E123", (49, 44), (50, 10), None),
    ("E123", (52, 40), (53, 10), None),
    ("E123", (55, 49), (56, 10), None),
    ("E130", (62, 71), (64, 2), (63, 7)),
    ("E123", (69, 49), (70, 10), None),
]


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    case = Case("postconditions", "temporal", "check", "err:E123", SOURCE)
    with tempfile.TemporaryDirectory(prefix="scfg_postconditions_") as folder:
        path = Path(folder) / case.src_rel
        path.write_text(SOURCE, encoding="utf-8")
        for tool in tools:
            check(tool, case, path, EXPECTED, 19)
    print(f"Postconditions passed {len(EXPECTED)} exact reads and cleanup controls in {mode}")


if __name__ == "__main__":
    main()
