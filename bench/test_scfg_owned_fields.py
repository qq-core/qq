# SPDX-License-Identifier: Apache-2.0
"""Check transfers out of local records and the cleanup of remaining fields."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .cases import Case
    from .safety_cfg_cutover import ROOT, invoke
    from .scfg_test_args import parse_compilers
else:
    from cases import Case
    from safety_cfg_cutover import ROOT, invoke
    from scfg_test_args import parse_compilers


PIECE = """mut order uint=0
struct Piece: code uint
Piece.close() uses state: order=order*10+code
"""
ROW = PIECE + """struct Row: left,middle,right Piece, rank uint
struct Result: item Piece, rank uint
fetch(n uint) ?Row:
 if n==0: return none
 Row{Piece{1},Piece{2},Piece{3},7}
"""


def cases():
    yield "iterator", """import std/vec
import std/str
struct Input: name str.Buf, rank int
struct Output: name str.Buf, rank int
main() int uses alloc:
 rows=vec.new<Input>()
 rows.push(Input{str.buf_from("red"),7})
 rows.push(Input{str.buf_from("blue"),3})
 out=vec.new<Output>()
 for r in rows.into_iter():
  out.push(Output{r.name,r.rank})
 if out.len!=2: return 1
 if out[0].rank!=7||out[1].rank!=3: return 2
 if out[0].name!="red"||out[1].name!="blue": return 3
 0
""", None
    yield "iteration", ROW + """run(n uint) uint uses state:
 while r=fetch(n):
  out=Result{r.middle,r.rank}
  n-=1
  if n>0: continue
  return out.rank
 0
main() int uses state:
 if run(2)!=7: return 1
 if order!=231231: return 2
 0
""", None
    yield "replace", ROW + """run() uint uses state:
 while r=fetch(1):
  out=Result{r.middle,r.rank}
  r.middle=Piece{4}
  return out.rank
 0
main() int uses state:
 if run()!=7: return 1
 if order!=2341: return 2
 0
""", None
    yield "compound", PIECE + """struct Pair: left,right Piece
struct Group: pair Pair, spare Piece
run() uint uses state:
 a=Group{Pair{Piece{1},Piece{2}},Piece{3}}
 b=a.pair
 if b.left.code==1:
  c=Pair{b.right,a.spare}
  part=c.left
  if part.code!=2: return 0
 b.left=Piece{4}
 return b.left.code
main() int uses state:
 if run()!=4: return 1
 if order!=2314: return 2
 0
""", None
    # Both the inline and the second binding mask need bits above 31.
    padding = ",".join(f"p{i}" for i in range(95))
    yield "wide", PIECE + f"""struct Group:
 first Piece
 {padding} uint
 last Piece
run() uint uses state:
 a=Group{{first=Piece{{3}},last=Piece{{5}}}}
 out=a.first
 return out.code
main() int uses state:
 if run()!=3: return 1
 if order!=35: return 2
 0
""", None
    yield "branch", ROW + """take(item Piece) uint uses state: item.code
run(flag bool) uint uses state:
 r=Row{Piece{1},Piece{2},Piece{3},7}
 selected=if flag: r.middle else: r.left
 return take(selected)+r.rank as int as uint
main() int uses state:
 if run(true)!=9||run(false)!=8: return 1
 if order!=231132: return 2
 0
""", None
    yield "twice", ROW + """run(n uint) uint uses state:
 while r=fetch(n):
  a=Result{r.middle,r.rank}
  b=Result{r.middle,r.rank}
  return a.rank+b.rank
 0
""", (12, 12)
    yield "parent", ROW + """Row.close() uses state: order+=rank
run(n uint) uint uses state:
 while r=fetch(n):
  out=Result{r.middle,r.rank}
  return out.rank
 0
""", (12, 14)
    yield "discard", PIECE + """struct Group: item Piece, _ uint
run() uint uses state:
 b=Group{Piece{1},2}
 moved=b.item
 b._=7
 return b._+moved.code
""", (7, 8)
    # Both a slice conversion and a receiver can expose a sibling's address.
    yield "array_view", """struct Piece: code uint
Piece.close(): code=0
struct Row: first,second [1]byte, item Piece
pos(s const []byte) uint uses mem: &s[0] as uint
read() bool uses mem:
 r=Row{[1],[2],Piece{3}}
 adjacent=pos(r.first)+1==pos(r.second)
 part=r.item
 return adjacent&&part.code==3
""", (8, 7)
    yield "indexed_receiver", """struct Tag: n byte
Tag.pos() uint uses mem: &n as uint
struct Piece: code uint
Piece.close(): code=0
struct Row: first,second [1]Tag, item Piece
read() bool uses mem:
 r=Row{[Tag{1}],[Tag{2}],Piece{3}}
 part=r.item
 adjacent=r.first[0].pos()+1==r.second[0].pos()
 return adjacent&&part.code==3
""", (8, 7)
    yield "postcondition", """struct Piece: code uint
Piece.close(): code=0
struct Entry: item Piece, rank uint
read(x uint) uint ens entry.item.code==ret:
 entry=Entry{Piece{3},x}
 out=entry.item
 return out.code
""", (6, 6)


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        for name, code, error in cases():
            source = Path(folder) / (name + ".qq")
            source.write_text(code)
            case = Case(name, "temporal", "check", "err:E123" if error else "pass", code)
            want = [("E123", source.name, *error)] if error else []
            for binary in binaries:
                total += 1
                rows, _, status = invoke(binary, case, source, ROOT, ROOT, ("--no-cache",), 30, True)
                got = [(d["code"], Path(d["file"]).name, d["line"], d["col"]) for d in rows]
                if got != want or status != int(bool(want)):
                    print("FAIL", name, got, "expected", want)
                    continue
                if not error:
                    subprocess.run([binary, "run", "--release", "-t", "interp", source],
                                   cwd=folder, env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
                                   check=True, timeout=30)
                passed += 1
    print(f"Owned fields passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
