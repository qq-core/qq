#!/usr/bin/env python3
"""Check scalar map backing in sibling call borrows."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import ROOT, check


def cases():
    map_loan = """import std/map
struct Frame: tab map.Map<uint,uint>, other uint
read(src const *map.Map<uint,uint>,out *uint):
 *out=src.get(1) ??0
probe(f *Frame):
 read(&f.tab,&f.other)
"""
    yield "map_disjoint_output", map_loan, None
    entry = map_loan.replace(
        "probe(f *Frame):\n read(&f.tab,&f.other)",
        "probe(f *Frame) uses alloc:\n p=f.tab.entry(1)\n read(&f.tab,p)",
    )
    yield "map_live_entry", entry, 2
    yield "map_shared_string", """import std/map
import std/str
struct Frame: tab map.Map<uint,str>, out Buf
read(src const *map.Map<uint,str>,out *Buf) uses alloc:
 out.push(src.get(1) ?? "")
probe(f *Frame) uses alloc:
 f.tab.set(1,f.out.as_str())
 read(&f.tab,&f.out)
""", 2
    yield "map_external_pointer", """struct Map<K,V>: ptr const *byte, val V
Map<K,V>.get(key K) ?V: if *ptr==0: none else: val
struct Frame: tab Map<uint,uint>, out byte
read(src const *Map<uint,uint>,out *byte):
 *out=(src.get(1) ?? 0) as byte
probe(f *Frame):
 f.tab.ptr=&f.out
 read(&f.tab,&f.out)
""", 2
    for name, key, value, args, column in (
        ("map_numeric_slots", "uint", "uint", "1,((*s)[0] as uint)", None),
        ("map_byte_key", "byte", "uint", "(*s)[0],1", 2),
        ("map_byte_value", "uint", "byte", "1,(*s)[0]", 2),
    ):
        ty = f"map.Map<{key},{value}>"
        yield name, f"""import std/map
struct Frame: text str, tab {ty}
copy(s const *str,tab *{ty}) uses alloc:
 if (*s).len>0: tab.set({args})
probe(f *Frame) uses alloc:
 copy(&f.text,&f.tab)
""", column


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_map_", dir=ROOT / "target") as folder:
        for name, source, column in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            first = results[0]
            expected = Counter([("E132", len(source.splitlines()), column)] if column else [])
            if not matching_results(results) or first[1] or first[0] != expected:
                print("FAIL", name, [item[:2] for item in results], "expected", expected)
                continue
            passed += 1
    print(f"Scalar map borrows passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
