#!/usr/bin/env python3
"""Check symbolized C11 traps, including optimized code and worker thread boundaries."""

import argparse
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

MULTI = """inner(xs const []uint, i uint) uint:
 assert(i != 2)
 if i == 3: return at(xs, i) + 1
 xs[i]
outer(xs const []uint, i uint) uint:
 inner(
  xs, i) + 1
main() uses io:
 a = [11, 22, 33]
 n = args_len()
 if n == 1:
  print_u(outer(
   a, 0xffff_ffff_ffff_ffff))
 else: print_u(outer(a, n))
at(xs const []uint, i uint) uint: xs[i]
"""

# A successful return and an error return must both pop first's frame.
SLICE = """first(n uint) uint!odd:
 n % 2 == 0 else odd
 n
probe(xs const []uint, i uint) uint uses panic:
 n=first(i) !odd: i
 if n==1: return xs[2..n].len
 if n==2: return xs[0..n+4].len
 if n==3: return (100 /
  (n-3))
 trap()
 0
main() uses io panic:
 a=[1,2,3]
 print_u(probe(a,args_len()))
"""

STORE = """count(p *uint) uint:
 old=*p
 *p=old+1
 old
main() uses io:
 x=[1,2,3]
 n=args_len()
 x[count(&n)]=42
 print_u(n)
 print_u(x[1])
"""

INIT = """init(x uint) uint:
 assert(x == 4)
 x
mut value uint = init(3)
main() uses io state: print_u(value)
"""

CLEANUP = """struct Item: a uint
Item.close():
 assert(a == 99)
consume(n uint) uint:
 m = Item{n}
 m.a + 7
dispatch(f fn(uint) uint, n uint) uint: f(n)
main() uses io:
 print_u(dispatch(consume,args_len()))
"""

RECURSION = """boom(n uint) uint:
 if n==0: assert(false)
 boom(n-1)+1
main() uint: boom(80)
"""

WORKER = """worker(n uint):
 if n==0: assert(false)
main() uses mem sync:
 h=thread_spawn(worker,0)
 _=thread_join(h)
"""


def run(*args):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=60)


def build(qq, root, name, source, *flags, target="native"):
    src = root / f"{name}.qq"
    src.write_text(source, encoding="utf-8")
    out = root / (name + (".c" if target == "c11" else ".exe"))
    r = run(qq, "build", "-t", target, *flags, "-o", out, src)
    assert r.returncode == 0, (r.args, r.stderr)
    return out


def expect(exe, argc, expected):
    result = run(exe, *(["x"] * (argc - 1)))
    assert (result.returncode, result.stdout, result.stderr) == (1, "", expected), result


def multi(exe):
    outer = "  in outer (multi.qq:6)\n"
    inner = outer + "  in main (multi.qq:14)\n"
    expect(exe, 1, "qq trap 0x05 (bounds)\n  index 18446744073709551615 >= len 3\n"
           "  in inner (multi.qq:4)\n" + outer + "  in main (multi.qq:12)\n")
    expect(exe, 2, "qq trap 0x01 (assert)\n  in inner (multi.qq:2)\n" + inner)
    expect(exe, 3, "qq trap 0x05 (bounds)\n  index 3 >= len 3\n"
           "  in at (multi.qq:15)\n  in inner (multi.qq:3)\n" + inner)


def labels(qq, root):
    if os.name != "posix":
        return
    name = "fr\u00e9me\t\u0080\u0085\u009f\u00a0\u0405\x7f"
    safe = "fr\u00e9me????\u00a0\u0405?.qq"
    source = "inner() int:\n assert(false)\n 0\nmain() int: inner()\n"
    exe = build(qq, root, name, source, "--release", "-g")
    expect(exe, 1, f"qq trap 0x01 (assert)\n  in inner ({safe}:2)\n  in main ({safe}:4)\n")


def posix_backslash_label(qq, root):
    if os.name != "posix":
        return
    name = r"left\right"
    exe = build(qq, root, name, MULTI, "--release", "-g")
    expect(exe, 2, f"qq trap 0x01 (assert)\n  in inner ({name}.qq:2)\n"
           f"  in outer ({name}.qq:6)\n  in main ({name}.qq:14)\n")


def source_rows(qq, root):
    # The source map must survive even when there is no trap frame or call.
    pure = "main() uint:\n 42\n"
    for name in ("pure", "caf\u00e9 \u03a9 \u6771\u4eac \U0001f642"):
        c = build(qq, root, name, pure, "--debug", target="c11")
        rows = [line for line in c.read_text(encoding="utf-8").split("\n") if line.startswith("#line 2 ")]
        if not any(row.endswith(f'{name}.qq"') for row in rows):
            raise AssertionError(rows)
        exe = build(qq, root, name, pure, "-O0", "-g")
        result = run(exe)
        if (result.returncode, result.stdout, result.stderr) != (42, "", ""):
            raise AssertionError(result)
        if shutil.which("readelf") and exe.read_bytes().startswith(b"\x7fELF"):
            dump = run("readelf", "-SW", "--debug-dump=decodedline", exe)
            if dump.returncode != 0 or ".debug_info" not in dump.stdout:
                raise AssertionError(dump.stderr or dump.stdout[:1200])
            if not re.search(rf"{re.escape(name)}\.qq\s+2\s+0x", dump.stdout):
                raise AssertionError(dump.stdout[-1200:])
    if os.name == "posix":
        long_path = "q" * 126 + '"quoted'
        result = run(build(qq, root, long_path, pure, "-g"))
        if (result.returncode, result.stdout, result.stderr) != (42, "", ""):
            raise AssertionError(result)


def flow_rows(qq, root):
    flow = """step(x uint) uint:
 y = 0 as uint
 while y < x:
  y += 2
 if y == 2:
  y += 8
 elif (
  y > 5 &&
  x > 1
 ):
  y += 16
 for i..x:
  y += i
 y
main() uses io:
 print_u(step(args_len()))
"""
    c = build(qq, root, "flow", flow, "-g", "-O0", target="c11")
    rows = re.findall(r'(?m)^#line (\d+) "[^\n]*flow\.qq"$', c.read_text())
    expected = {3, 5, 8, 9, 12, 13}
    missing = expected.difference(map(int, rows))
    if missing or rows.count("12") < 2:
        raise AssertionError((missing, rows))
    exe = build(qq, root, "flow", flow, "-g", "-O0")
    for args, expected_output in (([], "10\n"), (["x"] * 4, "32\n")):
        result = run(exe, *args)
        if (result.returncode, result.stdout, result.stderr) != (0, expected_output, ""):
            raise AssertionError(result)
    if shutil.which("readelf") and exe.read_bytes().startswith(b"\x7fELF"):
        dump = run("readelf", "--debug-dump=decodedline", exe)
        mapped = set(map(int, re.findall(r"flow\.qq\s+(\d+)\s+0x", dump.stdout)))
        if dump.returncode != 0 or not expected <= mapped:
            raise AssertionError((expected - mapped, dump.stderr))



def nested_rows(qq, root):
    source = """plus(x uint) uint: x + 2
some(x uint) ?uint:
 if x != 0: return x
 none

struct Pair: a,b uint
mut pair Pair = Pair{3,4}

choose(x uint) uint:
 y = x
 if x == 1:
  y += 10
 elif n = (
  some(x)
 ):
  y += n
 else:
  y = 41
 y

simple(x uint) uint:
 if (
  x +
  plus(x) > 4
 ):
  return 31
 32

ordered(x uint) uint:
 if (
  1 < x <
  (
   2 * x +
   plus(x)
  )
 ):
  return 71
 72

folded(x uint) uint:
 if (
  1 <=
  (
   x +
   plus(x)
  ) <
  9
 ):
  return 81
 82

main() uses io state:
 x = args_len() - 1
 print_u(choose(x))
 print_u(simple(x))
 print_u(ordered(x))
 print_u(folded(x))
 print_u(pair.b)
"""
    c = build(qq, root, "call-rows", source, "-g", "-O0", target="c11")
    mapped = {}
    for number, body in re.findall(r'(?m)^#line (\d+) "[^\n]*call-rows\.qq"\n([^\n#]*)', c.read_text()):
        row = int(number)
        mapped[row] = mapped.get(row, "") + body
    # A call keeps its row and the enclosing test resumes at its own row.
    missing = {n for n in (14, 23, 33, 42) if "if (" not in mapped.get(n, "")}
    if missing:
        raise AssertionError(("condition rows", missing))
    missing = {n for n in (14, 24, 34, 45) if not re.search(r"\bqq_f\d+\(", mapped.get(n, ""))}
    if missing:
        raise AssertionError(("call rows", missing))
    if "memmove(qq_globals," not in mapped.get(7, ""):
        raise AssertionError("missing initializer row")
    exe = build(qq, root, "call-rows", source, "-g", "-O0")
    for n, output in ((0, "41\n32\n72\n81\n4\n"), (1, "11\n32\n72\n81\n4\n"),
                      (2, "4\n31\n71\n81\n4\n"), (4, "8\n31\n71\n82\n4\n")):
        result = run(exe, *(["x"] * n))
        if (result.returncode, result.stdout, result.stderr) != (0, output, ""):
            raise AssertionError(result)


def inline_rows(qq, root):
    source = """calc(n uint) uint:
 value = n * 19
 value + 9
main() uses io:
 print_u(calc(args_len()))
"""
    for flags in (("-O0",), ("--release", "-O2")):
        c = build(qq, root, "inline-row", source, "-g", *flags, target="c11")
        rows = re.findall(r'(?m)^#line (\d+) "[^\n]*inline-row\.qq"\n([^#\n]+)', c.read_text())
        times = [row for row, body in rows if "*19ULL" in body]
        plus = [row for row, body in rows if "+9ULL" in body]
        if (times, plus) != (["2"], ["3"]):
            raise AssertionError((flags, times, plus))
        exe = build(qq, root, "inline-row", source, "-g", *flags)
        for count, output in ((0, "28\n"), (2, "66\n")):
            result = run(exe, *(["x"] * count))
            if (result.returncode, result.stdout, result.stderr) != (0, output, ""):
                raise AssertionError(result)


def suite(qq, root):
    source_rows(qq, root)
    expect(build(qq, root, "multi", MULTI), 1, "qq trap 0x5\n")
    c = build(qq, root, "multi", MULTI, "--debug", target="c11")
    exe = root / "c11.exe"
    cc = shutil.which("clang") or "cc"
    r = run(cc, "-std=c11", "-O0", c, "-o", exe)
    assert r.returncode == 0, r.stderr
    multi(exe)
    multi(build(qq, root, "multi", MULTI, "--release", "-g"))
    labels(qq, root)

    exe = build(qq, root, "slice", SLICE, "--release", "-g")
    for n, (line, reason) in enumerate((
        (6, "0x05 (bounds)\n  lo 2 > hi 1"),
        (7, "0x05 (bounds)\n  hi 6 > len 3"),
        (8, "0x10 (div0)"),
        (10, "0x04 (trap)"),
    ), 1):
        expect(exe, n, f"qq trap {reason}\n  in probe (slice.qq:{line})\n  in main (slice.qq:14)\n")

    exe = build(qq, root, "store", STORE, "-g")
    r = run(exe)
    assert (r.returncode, r.stdout, r.stderr) == (0, "2\n42\n", ""), r
    expect(exe, 3, "qq trap 0x05 (bounds)\n  index 3 >= len 3\n  in main (store.qq:8)\n")

    exe = build(qq, root, "fstore", INIT, "-g")
    expect(exe, 1, "qq trap 0x01 (assert)\n  in init (fstore.qq:2)\n  in <init> (fstore.qq:4)\n")
    exe = build(qq, root, "inspect", CLEANUP, "-g", "--release")
    expect(exe, 1, "qq trap 0x01 (assert)\n  in Item.close (inspect.qq:3)\n"
           "  in consume (inspect.qq:6)\n  in dispatch (inspect.qq:7)\n  in main (inspect.qq:9)\n")

    exe = build(qq, root, "rec", RECURSION, "-g", "--release")
    expect(exe, 1, "qq trap 0x01 (assert)\n  in boom (rec.qq:2)\n"
           + "  in boom (rec.qq:3)\n" * 63 + "  ... (stack truncated)\n")
    exe = build(qq, root, "worker", WORKER, "--debug")
    expect(exe, 1, "qq trap 0x01 (assert)\n  in worker (worker.qq:2)\n")
    posix_backslash_label(qq, root)
    print(f"PASS {qq} C11 trap diagnostics")


def join_rows(qq, root):
    source = """write(p *uint, x uint):
 *p = (
  if x == 2:
   x + 3
  else:
   x + 7
 ) * 11

main() uses io:
 x = args_len() - 1
 y = 0 as uint
 write(&y, x)
 print_u(y)
"""
    c = build(qq, root, "join-store", source, "-g", "-O0", target="c11")
    rows = re.findall(r'(?m)^#line (\d+) "[^\n]*join-store\.qq"\n([^\n#]*)', c.read_text())
    # Check the pointer store independently of whether the product was inlined.
    stores = {int(row) for row, body in rows if int(row) < 9 and re.search(r"\*\(qq_u64\*\)\(\w+\)=", body)}
    branches = {int(row) for row, body in rows if "if (" in body}
    if stores != {2} or 3 not in branches:
        raise AssertionError(("condition and enclosing store rows", branches, stores))
    exe = build(qq, root, "join-store", source, "-g", "-O0")
    for n, expected in ((0, "77\n"), (2, "55\n"), (4, "121\n")):
        result = run(exe, *(["x"] * n))
        if (result.returncode, result.stdout, result.stderr) != (0, expected, ""):
            raise AssertionError(result)


def source_bodies(c, name):
    row = None
    for text in c.read_text(encoding="utf-8").splitlines():
        marker = re.fullmatch(r'#line (\d+) "([^"\n]+)"', text)
        if marker:
            row = int(marker[1]) if marker[2].endswith(name) else None
        elif row is not None:
            yield row, text
            row += 1


def match_rows(qq, root):
    source = """select(n uint) uint:
 match n:
  2
  | 7 => 29
  11 | 23 => 59

main() uses io state:
 print_u(select(args_len() - 1))
"""
    c = build(qq, root, "match-rows", source, "-g", "-O0", target="c11")
    tests, exits, defaults = {}, set(), set()
    for row, text in source_bodies(c, "match-rows.qq"):
        for value in re.findall(r"==(2|7|11|23)ULL\b", text):
            tests.setdefault(int(value), set()).add(row)
        if row <= 6 and re.search(r"\breturn [a-zA-Z_]\w*;", text):
            exits.add(row)
        if re.search(r"\br\d+=0ULL;|\bqqt_\d+ QQ_TEMP=\{0\}", text):
            defaults.add(row)
    if (tests, exits, defaults) != ({2: {3}, 7: {4}, 11: {5}, 23: {5}}, {2}, {2}):
        raise AssertionError(("pattern condition and join rows", tests, exits, defaults))
    exe = root / "match-rows.exe"
    cc = shutil.which("clang") or "cc"
    result = run(cc, "-std=c11", "-O0", c, "-o", exe)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    for n, expected in ((2, "29\n"), (7, "29\n"), (11, "59\n"), (23, "59\n"), (3, "0\n")):
        result = run(exe, *(["x"] * n))
        if (result.returncode, result.stdout, result.stderr) != (0, expected, ""):
            raise AssertionError(result)


def match_continuation_rows(qq, root, selfhost=False):
    source = """write(p *uint, x uint):
 *p = (
  77 / x +
  (match x {
   2
   | 7 => x + 3,
   _ => x + 7
  }) +
  35 / (x - 1)) * 11

main() uses io:
 y = 0 as uint
 write(&y, args_len() - 1)
 print_u(y)
"""
    name = "match-continuation"
    c = build(qq, root, name, source, "-g", "-O0", target="c11")
    store = r"\(\*qqt_\d+\)=" if selfhost else r"\*\(qq_u64\*\)\(r\d+\)="
    rows = list(source_bodies(c, f"{name}.qq"))
    stores = {row for row, text in rows if row < 11 and re.search(store, text)}
    if stores != {2}:
        raise AssertionError(("enclosing store row", stores))
    if selfhost:
        checks = {row for row, text in rows if re.search(r"qq_udiv\(\d+,", text)}
        if checks != {3, 9}:
            raise AssertionError(("division rows", checks))
    exe = root / f"{name}.exe"
    cc = shutil.which("clang") or "cc"
    result = run(cc, "-std=c11", "-O0", c, "-o", exe)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    for n, expected in ((2, "858\n"), (3, "572\n"), (7, "286\n")):
        result = run(exe, *(["x"] * n))
        if (result.returncode, result.stdout, result.stderr) != (0, expected, ""):
            raise AssertionError(result)
    for n, row in ((0, 3), (1, 9)):
        result = run(exe, *(["x"] * n))
        if result.returncode != 1 or result.stdout or f"{name}.qq:{row}" not in result.stderr:
            raise AssertionError(result)


def indexed_store_rows(qq, root):
    source = """write(xs []uint, i uint):
 (
  xs[i]
 ) = 17

main() uses io:
 a = [0 as uint, 0, 0]
 write(a[..], args_len() - 1)
 print_u(a[0] + a[1] + a[2])
"""
    c = build(qq, root, "indexed-store", source, "-g", "-O0", target="c11")
    rows = list(source_bodies(c, "indexed-store.qq"))
    checks = {row for row, text in rows if "=qq_idx(" in text}
    stores = {row for row, text in rows if re.search(r"\(\*qqt_\d+\)=17ULL;", text)}
    if (checks, stores) != ({3}, {2}):
        raise AssertionError(("index check and store rows", checks, stores))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_c11_traps_") as td:
        flow_rows(args.qq.resolve(), Path(td))
        nested_rows(args.qq.resolve(), Path(td))
        join_rows(args.qq.resolve(), Path(td))
        inline_rows(args.qq.resolve(), Path(td))
        match_rows(args.qq.resolve(), Path(td))
        match_continuation_rows(args.qq.resolve(), Path(td))
        suite(args.qq.resolve(), Path(td))
        if args.selfhost:
            match_rows(args.selfhost.resolve(), Path(td))
            match_continuation_rows(args.selfhost.resolve(), Path(td), selfhost=True)
            indexed_store_rows(args.selfhost.resolve(), Path(td))
            suite(args.selfhost.resolve(), Path(td))


if __name__ == "__main__":
    main()
