#!/usr/bin/env python3
"""Check aggregate returns from terminating matches and preserve real fallthrough."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]

ALL_EXIT = """struct Pair: value, tag uint
enum Item<T>: Left(T), Right(T)
enum Empty<T> {}
pick(stop,inner bool, kind str, item const *Item<uint>) uses io panic mem:
 defer: puts("cleanup")
 if stop:
  if kind=="bool":
   return match inner:
    true: trap()
    false: trap()
  if kind=="enum":
   return match item:
    .Left(n) | .Right(n): trap()
  empty=0 as Empty<uint>
  return match empty:
   1 | _: trap()
 Pair{7,8}
some_pair() ?Pair: Pair{7,8}
wrapped(stop,inner bool) uses io panic:
 defer: puts("cleanup")
 if stop:
  return match inner:
   true: trap()
   false: trap()
 some_pair()
main() uses io panic mem:
 stop=arg(1)=="stop"
 inner=arg(2)=="right"
 kind=arg(3)
 if kind=="optional":
  if x=wrapped(stop,inner): print_u(x.value)
  return
 item=if inner: Item<uint>.Right(29) else: Item<uint>.Left(19)
 print_u(pick(stop,inner,kind,&item).value)
"""

SCALAR_RESULT = """choose(stop,side bool) RESULT uses panic ens ready:
 if stop:
  return match side:
   true: trap()
   false: trap()
 ready=!stop
 7
main() uses panic: _=choose(false,true)
"""


PARTIAL = """struct Pair: value, tag uint
route(stop bool) uses io panic:
 defer: puts("cleanup")
 return match stop:
  true: trap()
  false: Pair{9,10}
main() uses io panic: print_u(route(arg(1)=="stop").value)
"""

ENUM = """struct Pair: value, tag uint
enum Side: Left, Right
choose(side Side) uses io panic:
 defer: puts("cleanup")
 return match side:
  Side.Left: trap()
  Side.Right: Pair{11,12}
main() uses io panic: print_u(choose(Side.Right).value)
"""

NONEXHAUSTIVE = """struct Pair: value, tag uint
fallback(value uint) uses io panic:
 defer: puts("cleanup")
 match value:
  0: trap()
 Pair{3,4}
main() uses io panic: print_u(fallback(1).value)
"""


EMPTY = """enum Empty {}
plain(x Empty) uint:
 match x {}
 19
pointer(x const *Empty) uint:
 match x:
  1: return 41
 23
covered(x Empty) uint: return match x:
 _: 5
main() uses io mem:
 x=0 as Empty
 print_u(plain(x)+pointer(&x)+covered(x))
"""


RAW_ENUM = """enum Side: Left, Right
statement(x Side) uint:
 match x:
  .Left: return 17
  .Right: return 19
 47
value(x Side) uint: return match x:
 .Left: 17
 .Right: 19
unit(x Side) ?void uses panic: return match x:
 .Left: trap()
 .Right: trap()
main() uses io mem panic:
 x=7 as Side
 if unit(x)!=none: print_u(statement(x)+value(x))
"""


TEMPORARY_SCRUTINEE = """mut trace=0
struct Leaf: n uint
enum Mark: A,B
Leaf.close() uses state: trace=trace*10+n
Mark.close() uses state:
 match *self:
  Mark.A: trace=trace*10+8
  Mark.B: trace=trace*10+9
make(n uint) Leaf: Leaf{n}
mark(left bool) Mark: if left: Mark.A else: Mark.B
observe(left bool) uint uses state:
 defer: trace=trace*10+4
 return match (if left: make(3) else: make(5)):
  _: trace
main() uses state io:
 left=arg(1)=="left"
 print_u(observe(left))
 print_u(trace)
 named=make(7)
 match named:
  _: print_u(trace)
 print_u(named.n)
 match mark(left):
  Mark.B: print_u(trace+1000)
  _: print_u(trace)
 print_u(trace)
"""


def run(command, args, root, env):
    return subprocess.run([*command, *args], cwd=root, env=env, capture_output=True,
                          text=True, timeout=30)


def expect(command, args, root, env, code, output, trap=False):
    result = run(command, args, root, env)
    if (result.returncode, result.stdout) != (code, output):
        raise AssertionError(result)
    if trap:
        if "0x04" not in result.stderr or "cleanup" in result.stderr:
            raise AssertionError(result)
    elif result.stderr:
        raise AssertionError(result)


def program(compiler, target, cc, root, env, name, source):
    src, out = root / f"{name}.qq", root / f"{name}.exe"
    src.write_text(source, encoding="utf-8")
    if target == "interp":
        return [compiler, "run", "-t", "interp", src, "--"]
    code = root / f"{name}.c" if target == "c11" else out
    subprocess.run([compiler, "build", "-t", target, "--debug", "-o", code, src],
                   cwd=root, env=env, check=True, timeout=60)
    if target == "c11":
        subprocess.run([cc, "-std=c11", "-O0", code, "-lm", "-o", out],
                       cwd=root, check=True, timeout=30)
    return [out]


def suite(compiler, target, cc, root, env):
    command = program(compiler, target, cc, root, env, "all-exit", ALL_EXIT)
    for kind in ("bool", "enum", "empty", "optional"):
        expect(command, ["continue", "left", kind], root, env, 0, "cleanup\n7\n")
        for side in ("left", "right"):
            expect(command, ["stop", side, kind], root, env, 1, "", True)
    print("PASS terminating match returns", target)

    empty = program(compiler, target, cc, root, env, "empty-enum", EMPTY)
    expect(empty, [], root, env, 0, "47\n")
    print("PASS empty enum match fallback", target)

    raw = program(compiler, target, cc, root, env, "raw-enum", RAW_ENUM)
    expect(raw, [], root, env, 0, "47\n")
    print("PASS raw enum match fallback", target)

    scrutinee = program(compiler, target, cc, root, env, "temporary-scrutinee", TEMPORARY_SCRUTINEE)
    expect(scrutinee, ["left"], root, env, 0, "3\n34\n34\n7\n348\n348\n")
    expect(scrutinee, ["right"], root, env, 0, "5\n54\n54\n7\n1549\n549\n")
    print("PASS temporary scrutinee cleanup", target)

    if target != "interp":
        return
    # Only the live result reaches the postcondition, after ready is bound.
    src = root / "scalar.qq"
    for ty in ("uint", "?uint"):
        src.write_text(SCALAR_RESULT.replace("RESULT", ty), encoding="utf-8")
        result = run([compiler, "ir", "--no-opt", src], [], root, env)
        instructions = [line.strip() for line in result.stdout.splitlines()]
        if result.returncode or instructions.count("trap ens") != 1:
            raise AssertionError((ty, result))
    print("PASS terminating scalar match postconditions")

    src = root / "control.qq"
    for name, source, args, expected in (
        ("partial", PARTIAL, ["continue"], "cleanup\n9\n"),
        ("enum", ENUM, [], "cleanup\n11\n"),
        ("nonexhaustive", NONEXHAUSTIVE, [], "cleanup\n3\n"),
    ):
        src.write_text(source, encoding="utf-8")
        expect([compiler, "run", "-t", "interp", src, "--"], args, root, env, 0, expected)
        print("PASS", name, "match control")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    compiler = str(args.qqc.resolve())
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_stage0_exhaustive_match_") as td:
        root = Path(td)
        for target in ("interp", "native", "c11"):
            suite(compiler, target, args.cc, root, settings)


if __name__ == "__main__":
    main()
