#!/usr/bin/env python3
"""Check that moving an owned payload out of a Cell separates its backing."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import check
from scfg_test_args import matching_results, parse_compilers


SOURCE = """import std/cell
import std/vec

write(old *Vec<byte>, cell *cell.Cell<Vec<byte>>) uses alloc:
 old.push('b')
 fresh=vec.new<byte>()
 fresh.push('z')
 cell.set(fresh)

exchange(slot ?*cell.Cell<Vec<byte>>) uses alloc:
 if c=slot:
  use old=c.replace(vec.new<byte>())
  write(&old,c)
  assert(old.len==2&&old[0]=='a'&&old[1]=='b')

main() int uses alloc:
 init=vec.new<byte>()
 init.push('a')
 use c=cell.new(init)
 exchange(&c)
 final=c.replace(vec.new<byte>())
 assert(final.len==1&&final[0]=='z')
 final.close()
 0
"""


def cases():
    yield "swap_owned", """import std/cell
import std/str
struct Box: data cell.Cell<str.Buf>
Box.exchange(q const *cell.Cell<str.Buf>): data.swap(q)
check(b const *Box,p,q const *cell.Cell<str.Buf>):
 p.swap(q)
 q.swap(q)
 b.exchange(p)
""", []
    aliases = """import std/cell
import std/str
check() uses alloc:
 c=cell.new(str.buf_from("a"))
 p const *cell.Cell<str.Buf>=&c
 q const *cell.Cell<str.Buf>=&c
 use old=p.replace(str.buf_from("b"))
 use next=q.replace(str.buf_from("c"))
"""
    yield "owned_aliases", aliases + " p.set(str.buf_from(\"d\"))\n", []
    yield "owned_moved", aliases + " use last=cell.into_inner(c)\n p.set(str.buf_new())\n", [("E130", 10, 2)]
    yield "swap_pointer", """import std/cell
check(p,q const *cell.Cell<*uint>): p.swap(q)
""", [("E114", 2, 37)]

    yield "independent_owner", SOURCE, ()
    stale = SOURCE.replace("  write(&old,c)", "  view=old[..]\n  write(&old,c)")
    stale = stale.replace("old[1]=='b')", "old[1]=='b')\n  _=view[0]")
    yield "stale_view", stale, (("E130", 16, 5),)
    alias = SOURCE.replace("write(old *Vec<byte>, cell *cell.Cell<Vec<byte>>) uses alloc:",
                           "write_twice(a,b *Vec<byte>) uses alloc:")
    alias = alias.replace(" old.push('b')\n fresh=vec.new<byte>()\n fresh.push('z')\n cell.set(fresh)",
                          " a.push('b')\n b.push('c')")
    alias = alias.replace("  write(&old,c)", "  write_twice(&old,&old)")
    yield "same_owner", alias, (("E132", 11, 3),)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    compilers, mode = parse_compilers(parser)
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_cell_replace_") as folder:
        for name, source, expected in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            results = [check(binary, path) for binary in compilers]
            first = results[0]
            if not matching_results(results):
                raise AssertionError((name, results))
            sites, imported, _ = first
            if imported or sites != Counter(expected):
                raise AssertionError((name, sites, imported, expected))
            count += 1
    print(f"Cell replacement passed {count} {mode} cases")


if __name__ == "__main__":
    main()
