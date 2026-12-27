#!/usr/bin/env python3
"""Check indexed closes under borrowed fixed arrays with no local cleanup."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check


def cases():
    head = """struct Item: n uint
Item.close(): n=0
struct Group: items Item[2]
Group.close(): items[0].close()
struct Box: child,other Group
run(b,next *Box):
 b.child.items[0].close()
"""
    yield "parent", head + " b.child.close()\n", 8
    yield "sibling", head + " b.other.close()\n", 0
    yield "duplicate", head + " b.child.items[0].close()\n", 8
    yield "different_index", head + " b.child.items[1].close()\n", 0
    yield "different_parameter", head + " next.child.close()\n", 0
    yield "rebind", head + " b=next\n b.child.close()\n", 0
    alias = head.replace(" b.child.items[0].close()", " p=&b.child.items[0]\n p.close()")
    yield "alias_parent", alias + " b.child.close()\n", 8
    yield "alias_sibling", alias + " b.other.close()\n", 8
    yield "alias_drop", alias.replace(" p.close()", " drop_val(p)"), 8
    drop = head.replace("b.child.items[0].close()", "drop_val(&b.child.items[0])")
    yield "drop_parent", drop + " b.child.close()\n", 8
    yield "drop_sibling", drop + " b.other.close()\n", 0
    # Wide siblings must remain distinct from the nested array owner.
    inner = ",".join(f"pad{i}" for i in range(31))
    outer = ",".join(f"pad{i}" for i in range(61))
    wide = head.replace("struct Box: child,other Group",
                        f"struct Child: {inner} uint, group Group\nstruct Box: child Child, {outer} uint, other Group")
    wide = wide.replace("b.child.items", "b.child.group.items")
    yield "wide_parent", wide + " b.child.group.close()\n", 9
    yield "wide_sibling", wide + " b.other.close()\n", 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    compilers = args.stage0.resolve(), args.selfhost.resolve()
    if compilers[0].samefile(compilers[1]):
        parser.error("provide distinct Stage 0 and Selfhost binaries")
    (ROOT / "target").mkdir(exist_ok=True)
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_storage_", dir=ROOT / "target") as folder:
        for name, source, line in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            first, second = (check(binary, path) for binary in compilers)
            assert first == second, (name, first, second)
            local, other, _ = first
            expected = Counter([("E123", line, 2)] if line else [])
            assert not other and local == expected, (name, first, expected)
            count += 1
    print(f"Borrowed storage passed {count} paired cases")


if __name__ == "__main__":
    main()
