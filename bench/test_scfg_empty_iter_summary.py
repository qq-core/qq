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


def invariant_cases():
    # Head checks include the final test. Per-item checks need an accepted item.
    for name, loop, runs in (
        ("head", "while false", True),
        ("terminal", "for i..0", True),
        ("empty", "for i in 2..=1", False),
        ("filtered", "for i..2 if false", False),
        ("selected", "for i..1 if true", True),
        ("item", "for i in [3]", True),
        ("bound", "while n=next_item()", True),
    ):
        source = f"""import std/box
finish(p *box.Box<uint>) bool uses alloc:
 p.close()
 true
next_item() ?uint: 1
walk(p *box.Box<uint>) uses alloc:
 {loop} inv true inv finish(p): break
main() uses alloc:
 value=box.new(7)
 walk(&value)
 _=value.get()
"""
        expected = Counter([("E123", 10, 2), ("E123", 11, 4)]) if runs else Counter()
        yield f"invariant_{name}", source, expected

    # The item carries the input through a call resolved on a later summary pass.
    item = """import std/box
walk(item *box.Box<uint>) uses alloc:
 for entry in [item] if true inv forward(entry): break
forward(entry *box.Box<uint>) bool uses alloc: finish(entry)
finish(entry *box.Box<uint>) bool uses alloc:
 entry.close()
 true
main() uses alloc:
 value=box.new(4)
 walk(&value)
 _=value.get()
"""
    yield "invariant_item_input", item, Counter([("E123", 10, 2), ("E123", 11, 4)])

    receiver = """struct Gauge: count uint
Gauge.tick() bool:
 count++
 true
Gauge.walk():
 for i..1 if true inv self.tick(): break
read(g const *Gauge): g.walk()
main():
 g=Gauge{}
 read(&g)
"""
    yield "invariant_receiver", receiver, Counter([("E114", 7, 23)])


def cases():
    yield from invariant_cases()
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
