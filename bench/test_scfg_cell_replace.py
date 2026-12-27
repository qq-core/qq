#!/usr/bin/env python3
"""Check that moving an owned payload out of a Cell separates its backing."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import check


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
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    compilers = args.stage0.resolve(), args.selfhost.resolve()
    if compilers[0].samefile(compilers[1]):
        parser.error("provide distinct Stage 0 and Selfhost binaries")
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_cell_replace_") as folder:
        for name, source, expected in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            first, second = (check(binary, path) for binary in compilers)
            assert first == second, (name, first, second)
            sites, imported, _ = first
            assert not imported and sites == Counter(expected), (name, sites, imported, expected)
            count += 1
    print(f"Cell replacement passed {count} paired cases")


if __name__ == "__main__":
    main()
