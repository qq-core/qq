#!/usr/bin/env python3
"""Check vector views across calls through a receiver's pointer fields."""
import argparse
import json
import os
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_cutover_gate import ROOT, check


def cases():
    source = """import std/vec
struct Comp: ops *vec.Vec<uint>
Comp.bump() uses alloc: ops.push(8)
run() uint uses alloc:
 ops=vec.new<uint>()
 ops.push(7)
 cp=Comp{ops=&ops}
 view=ops.as_slice()
 cp.bump()
 view[0]
"""
    yield "receiver_write", source, True
    yield "receiver_read", source.replace("ops.push(8)", "_=ops.len"), False
    yield "fresh_view", source.replace(" view=ops.as_slice()\n cp.bump()", " cp.bump()\n view=ops.as_slice()"), False
    yield "pointer_read", source.replace("view=ops.as_slice()", "alias=&ops").replace("view[0]", "alias.len"), False
    pair = source.replace("ops *vec", "ops,other *vec").replace(
        " cp=Comp{ops=&ops}", " other=vec.new<uint>()\n cp=Comp{other=&other ops=&ops}")
    sibling = pair.replace("ops.push(8)", "other.push(8)")
    yield "sibling_write", sibling, False
    yield "selected_write", sibling.replace("other=&other ops=&ops", "other=&ops ops=&other"), True
    yield "rebind", pair.replace("ops.push(8)", "ops=other"), False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_vector_view_", dir=ROOT / "target") as folder:
        for count, (name, source, stale) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in binaries)
            assert first == second, (name, first, second)
            actual, other, signature = first
            end = len(source.splitlines())
            expected = {("E130", end, 2): 1} if stale else {}
            assert actual == expected and not other, (name, expected, actual, other)
            if stale:
                row = json.loads(next(iter(signature)))
                for label, line, column in (("binding", end - 2, 7), ("mutation", end - 1, 2)):
                    assert (row[label]["line"], row[label]["col"]) == (line, column), (name, row)
    print(f"Both compilers passed {count} vector receiver checks")


if __name__ == "__main__":
    main()
