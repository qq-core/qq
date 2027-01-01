#!/usr/bin/env python3
"""Check which views outlive a write through a record's slice field."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from scfg_cutover_report import GateError
from scfg_test_args import matching_results, parse_compilers
from test_scfg_pointer_identity import check


FIXED = """import std/alloc

push(dst *alloc.Fixed<int>):
 dst.try_push(42) catch { oom: return }

main() int:
 slots int[8]
 fx=alloc.fixed<int>(slots[..])
 push(&fx)
 sl=fx.slice()
 return sl[0]
"""

BATCH = """struct Batch: used uint,items []uint
wrap(data []uint) Batch: Batch{items=data}
put(b *Batch):
 b.items[b.used]=2
 b.used++
"""

READ = """run() uint:
 a uint[4]
 b=wrap(a[..])
 put(&b)
 b.items[0]
"""


def cases():
    yield "fixed", FIXED, [], 2
    yield "fixed_copy", FIXED.replace(" push(&fx)\n sl=fx.slice()", " sl=fx.slice()\n push(&fx)"), [
        ("E130", (11, 9), (10, 2), (8, 22))], 2

    code = BATCH + READ
    yield "returned", code, [], 3
    yield "literal", code.replace("wrap(a[..])", "Batch{items=a[1..3]}"), [], 3
    yield "repeated", code.replace(" put(&b)", " put(&b)\n put(&b)"), [], 3
    yield "nested", code.replace("struct Batch: used uint,items []uint",
                                 "struct Buffer: items []uint\nstruct Batch: used uint,buf Buffer").replace(
        "Batch{items=data}", "Batch{buf=Buffer{data}}").replace("b.items", "b.buf.items"), [], 3
    yield "forwarded", BATCH + "relay(x *Batch): put(x)\n" + READ.replace("put(&b)", "relay(&b)"), [], 4
    yield "escape", code.replace("run() uint:", "run() []uint:").replace(" b.items[0]", " b.items"), [
        ("E122", (6, 1), (6, 1), (8, 9))], 3

    for name, source, read, binding in (
        ("slice", "b.items", "old[0]", (8, 9)),
        ("record", "b", "old.items[0]", (8, 9)),
        ("array", "a[..]", "old[0]", (9, 6)),
    ):
        saved = code.replace(" put(&b)", f" old={source}\n put(&b)").replace(" b.items[0]", " " + read)
        yield "copy_" + name, saved, [("E130", (11, 2), (10, 2), binding)], 3

    yield "later_store", code.replace(" put(&b)", " put(&b)\n a[0]=1"), [
        ("E130", (11, 2), (10, 2), (8, 9))], 3
    prelude = BATCH + "poke(s []uint): s[0]=1\n"
    for name, target in (("array", "a[..]"), ("subslice", "a[1..3]"),
                         ("writer", "b.items"), ("window", "b.items[1..3]")):
        call = prelude + READ.replace(" put(&b)", f" put(&b)\n poke({target})")
        expected = [] if name == "writer" else [("E130", (12, 2), (11, 2), (9, 9))]
        yield "later_" + name, call, expected, 4

    named = prelude + READ.replace(" put(&b)", " put(&b)\n s=a[..]\n poke(s)")
    yield "later_named", named, [("E130", (13, 2), (12, 2), (9, 9))], 4
    yield "earlier_named", named.replace(" put(&b)\n", ""), [
        ("E130", (12, 2), (11, 2), (9, 9))], 4
    yield "other_named", named.replace("s=a[..]", "y uint[4]\n s=y[..]"), [], 4

    rebound = code.replace(" put(&b)", " put(&b)\n y uint[4]\n b=wrap(y[..])\n a[0]=3")
    yield "rebind_old", rebound, [], 3
    yield "rebind_new", rebound.replace("a[0]=3", "y[0]=3"), [
        ("E130", (13, 2), (12, 2), (11, 9))], 3

    # A call through the saved slice keeps it live. A new slice over
    # overlapping storage is a separate writer, including after a copy.
    windows = """poke(s []uint): s[0]=1
run(i uint) uint:
 a uint[8]
"""
    for name, source, actions, conflict in (
        ("saved", "a[..]", "poke(r)", False),
        ("temporary", "a[..]", "poke(r[1..])", True),
        ("copied", "a[..]", "l=r\n poke(l)", True),
        ("adjacent", "a[3..]", "poke(a[..3])", False),
        ("overlap", "a[3..]", "poke(a[..4])", True),
        ("partition", "a[i..]", "poke(a[..i])", False),
        ("same_side", "a[i..]", "poke(a[i..])", True),
        ("changed", "a[i..]", "i++\n poke(a[..i])", True),
        ("nested_window", "a[i..]", "l=a[..i]\n poke(l[1..])", False),
        ("copied_window", "a[i..]", "l=a[..i]\n m=l\n poke(m)", False),
        ("rebound_window", "a[i..]", "l=a[..i]\n l=a[i..]\n poke(l)", True),
    ):
        line = 5 + actions.count("\n")
        expected = [("E130", (line + 1, 2), (line, 2), (4, 4))] if conflict else []
        yield name, windows + f" r={source}\n {actions}\n r[0]\n", expected, 2
    yield "element_address", windows + " r=&a[7]\n poke(a[..3])\n *r\n", [], 2


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_slice_record_calls_") as folder:
        for total, (name, source, expected, functions) in enumerate(cases(), 1):
            code = "err:" + expected[0][0] if expected else "pass"
            case = Case(name, "temporal", "check", code, source)
            path = Path(folder) / case.src_rel
            path.write_text(source, encoding="utf-8")
            try:
                results = [check(tool, case, path, expected, functions) for tool in tools]
                if not matching_results(results):
                    raise GateError("compiler reports differ")
            except GateError as error:
                print(f"FAIL {name} {error}")
            else:
                passed += 1
    print(f"Slice record calls passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
