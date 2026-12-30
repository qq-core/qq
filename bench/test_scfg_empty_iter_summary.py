#!/usr/bin/env python3
"""Check which effects of fixed-array iteration reach a caller."""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_cutover_gate import check
else:
    from scfg_test_args import parse_compilers
    from test_scfg_cutover_gate import check


def cases():
    for name, size, iterable, body, prelude, stale in (
        ("empty_body", 0, "items", "visit()", "", False),
        ("empty_filter", 0, "items if probe()", "_=0", "probe() bool uses state:\n visit()\n true\n", False),
        ("one_body", 1, "items", "visit()", "", True),
        ("one_filter", 1, "items if probe()", "_=0", "probe() bool uses state:\n visit()\n true\n", True),
        ("effectful_iterable", 0, "source(items)", "_=0", "source(items uint[0]) uint[0] uses state:\n visit()\n items\n", True),
    ):
        source = f"""mut visits=0
visit() uses state: visits+=1
{prelude}scan(items uint[{size}]) uses state:
 for _ in {iterable}: {body}
f(items uint[{size}]) uint uses state:
 p=&visits
 scan(items)
 *p
"""
        expected = Counter({("E130", len(source.splitlines()), 3): 1}) if stale else Counter()
        yield name, source, expected
    # The first argument stays borrowed while the second evaluates the loop.
    for size, items in enumerate(("[]", "[0]")):
        source = f"""import std/vec
struct State: items Vec<uint>
update(x *State) uint uses alloc:
 a uint[{size}]={items}
 for _ in a: x.items.push(1)
 1
add(a *uint, n uint): *a+=n
main() uses panic alloc:
 use s=State{{items=vec.from([10])}}
 add(&s.items[0],update(&s))
"""
        yield f"argument_{size}", source, Counter({("E132", 10, 2): 1}) if size else Counter()


def main():
    compilers, mode = parse_compilers(ArgumentParser(description=__doc__))
    passed = total = 0
    with TemporaryDirectory(prefix="scfg_empty_iter_") as folder:
        for name, source, expected in cases():
            path = (Path(folder) / (name + ".qq")).resolve()
            path.write_text(source, encoding="utf-8")
            total += 1
            actual = [check(binary, path)[:2] for binary in compilers]
            if actual != [(expected, 0)] * len(compilers):
                print("FAIL", name, actual, "expected", expected)
            else:
                passed += 1
    print(f"Fixed-array iteration summaries passed {passed}/{total} {mode} checks")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
