# SPDX-License-Identifier: Apache-2.0
"""Check which view a length or pointer read depends on after a sibling changes."""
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
    pair = """import std/str
struct Pair: left,right bytes
read() uses alloc mem:
 a=str.buf_from("a")
 b=str.buf_from("b")
 p=Pair{a[..],b[..]}
 a.clear()
"""
    for prop in ("len", "ptr"):
        for side in ("left", "right"):
            yield f"{side}_{prop}", pair + f" _=p.{side}.{prop}\n", side == "left"
    yield "saved_pointer", pair.replace(" a.clear()", " q=p.left.ptr\n a.clear()") + " _=q\n", True
    yield "through_pointer", """struct Pair: left,right []uint
read() uses mem:
 a uint[2]
 b uint[2]
 p=Pair{}
 p.left=a[..]
 p.right=b[..]
 p.left.ptr[0]=1
 a[0]=2
 _=p.left.len
""", True

    yield "loaded_string", """exchange(first, second *str):
 saved=*first
 *first=*second
 *second=saved
main():
 left="east"
 right="west"
 exchange(&left,&right)
 _=right.len
""", False
    yield "repeat_string", """import std/mem
main():
 a="low"
 b="high"
 for _..2: mem.swap(&a,&b)
 _=a.len
""", False
    for clear in (False, True):
        change = " owner.clear()\n" if clear else ""
        yield f"stored_view_{clear}", f"""import std/mem
import std/str
main() uses alloc:
 use owner=str.buf_from("leaf")
 src=owner.as_str()
 dst="stem"
 mem.swap(&src,&dst)
{change} _=dst.len
""", clear

    for ty, elem in (("bytes", "byte"), ("[]uint", "uint")):
        exchange = f"""import std/vec
exchange(left,right *{ty}):
 saved=*left
 *left=*right
 *right=saved
observe() uses alloc:
 use first=vec.zeros<{elem}>(3)
 use second=vec.zeros<{elem}>(4)
 a {ty}=first.as_slice()
 b {ty}=second.as_slice()
 exchange(&a,&b)
"""
        yield f"{elem}_loaded", exchange + " _=b.len\n", False
        for changed, read in (("first", "b"), ("second", "a")):
            yield f"{elem}_swap_{read}", exchange + f" {changed}.clear()\n _={read}.len\n", True

        copy = f"""import std/vec
struct Pair: view,other {ty}
struct Record: pair Pair
copy(left,right *{ty},enabled bool):
 if enabled: *left=*right
observe(enabled bool) uses alloc:
 use first=vec.zeros<{elem}>(3)
 use second=vec.zeros<{elem}>(4)
 use adjacent=vec.zeros<{elem}>(5)
 use spare=vec.zeros<{elem}>(6)
 a=Record{{Pair{{first.as_slice() adjacent.as_slice()}}}}
 b=Record{{Pair{{second.as_slice() spare.as_slice()}}}}
 dst=&a.pair.view
 src=&b.pair.view
 copy(dst,src,enabled)
"""
        for changed, read in (("first", "view"), ("second", "view"), ("second", "other"), ("spare", "view")):
            tail = f" {changed}.clear()\n _=a.pair.{read}.len\n"
            yield f"{elem}_{changed}_{read}", copy + tail, read == "view" and changed != "spare"

    branch = """import std/str
struct Part: text str
struct Record: part Part
wrap(value str) Part: Part{value}
copy(out,input *str): *out=*input
observe(flag bool) uses alloc:
 use initial=str.buf_from("one")
 use alternate=str.buf_from("two")
 field=Record{wrap(initial.as_str())}
 if flag: field.part.text=alternate.as_str()
 result=""
 copy(&result,&field.part.text)
"""
    for owner in ("initial", "alternate"):
        yield f"joined_{owner}", branch + f" {owner}.clear()\n _=result.len\n", True


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        for name, source, stale in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            actual, other, _ = results[0]
            expected = Counter([("E130", len(source.splitlines()), 4)] if stale else [])
            if not matching_results(results) or other or actual != expected:
                print("FAIL", name, [r[:2] for r in results], "expected", expected)
            else:
                passed += 1
    print(f"View descriptor reads passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
