#!/usr/bin/env python3
"""Check source lines at AArch64 calls and keep cleanup locations distinct."""
import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact


ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
SOURCE = """first(n uint) uint uses io:
 print_u(n+10)
 n+2

second(n uint) uint:
 if n!=0: return n+3
 6

record(x,y uint) uint uses io:
 print_u(y)
 x+y

blend(n uint,f fn(uint) uint) uint uses io:
 v=record(
  first(n),
  f(n)
 )
 v+9

main() uses io state:
 print_u(blend(args_len(),second))
 print_u(replace(args_len()))
 print_nested(closed)

mut closed=0

struct Resource: n uint
Resource.close() uses state:
 closed=closed*10+n

owned(n uint) Resource: Resource{n}

touch(n uint) uint uses io:
 print_u(n+40)
 n+1

observe(n uint) uses io state:
 print_u(n+50)
 closed=closed*10+3

replace(n uint) uint uses io state:
 r=owned(n)
 if n!=0:
  r=(
   owned(touch(n))
  )
 defer:
  observe(n)
 return (
  touch(r.n)
 )

print_nested(n uint) uses io:
 print_u(
  first(n)
 )
"""
RESULT = '11\n4\n16\n41\n42\n51\n3\n142\n134\n'

OPTIONAL_DIRECT = """touch(n uint) uint uses io:
 print_u(n+40)
 n+1

lookup(n uint) ?uint uses io:
 print_u(n+50)
 assert(n<3)
 if n==0: return none
 n+7

choose(n uint) uint uses io:
 if n==0:
  print_u(30)
  return 0
 elif x=(
  lookup(
   touch(n)
  )
 ):
  return x
 0

main() uses io:
 print_u(choose(args_len()))
"""

OPTIONAL_INDIRECT = """touch(n uint) uint uses io:
 print_u(n+40)
 n+1

table(n uint) ?uint:
 assert(n<3)
 if n==0: return none
 n+7

choose(n uint,f fn(uint) ?uint) uint uses io:
 defer:
  print_u(88)
 if n==0:
  print_u(20)
  return 0
 elif x=(
  f(
   touch(n)
  )
 ):
  return x
 0

coalesce(n uint,f fn(uint) ?uint) uint uses io:
 (
  f(
   touch(n)
  )
 ) ?? 70

main() uses io:
 n=args_len()
 print_u(choose(n,table))
 print_u(coalesce(n,table))
"""


def require(condition, details):
    if not condition:
        raise ValueError(details)


def run(*args, cwd, check=True):
    return subprocess.run(args, cwd=cwd, text=True, check=check, capture_output=True, timeout=60)


def decoded_calls(image, functions):
    data = image.read_bytes()
    sections = run("readelf", "--wide", "--sections", image, cwd=image.parent).stdout
    text = re.search(r"\.text\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\b", sections)
    require(text, sections)
    vma, offset, size = (int(field, 16) for field in text.groups())
    symbols = run("readelf", "--wide", "--syms", image, cwd=image.parent).stdout
    funcs = {name: (int(pc, 16), int(count)) for pc, count, name in re.findall(
        r"(?m)^\s*\d+:\s+([\da-f]+)\s+(\d+)\s+FUNC\s+\w+\s+\w+\s+\d+\s+(\S+)$", symbols)}
    names = {pc: name for name, (pc, _) in funcs.items()}
    calls = {}
    for name in functions:
        start, count = funcs[name]
        require(vma <= start and start + count <= vma + size and count > 0 and count % 4 == 0, (name, funcs))
        begin = offset + start - vma
        words = [word for word, in struct.iter_unpack("<I", data[begin:begin + count])]
        rows = []
        for i, word in enumerate(words):
            pc = start + 4 * i
            if word >> 26 == 0b100101:  # BL (signed word displacement)
                disp = (word & 0x3ffffff) - ((word & 0x2000000) << 1)
                target = pc + 4 * disp
                rows.append((pc, names.get(target, hex(target))))
            elif word & 0xfffffc1f == 0xd63f0000:  # BLR
                rows.append((pc, "indirect"))
        if name == "blend":
            require(words[-1] == 0xd65f03c0, (name, words[-1]))  # RET X30
            rows.append((start + count - 4, "return"))
        calls[name] = rows
    return calls


def check_lines(image):
    calls = decoded_calls(image, ("blend", "replace", "first", "print_nested"))
    nested = calls["blend"]
    require([name for _, name in nested] == ["first", "indirect", "record", "return"], nested)
    # Cleanup calls must retain the assignment or return line after nested values are emitted.
    cleanup = [(pc, name) for pc, name in calls["replace"] if name in ("touch", "Resource.close")]
    require(cleanup and cleanup[0][1] == "touch", cleanup)
    writer = calls["first"]
    runtime = calls["print_nested"]
    require(len(writer) == 1 and [name for _, name in runtime] == ["first", writer[0][1]], (writer, runtime))
    items = nested + runtime + cleanup
    result = run("addr2line", "-s", "-e", image, *(hex(pc) for pc, _ in items), cwd=image.parent)
    lines = result.stdout.splitlines()
    require(lines[:4] == [f"calls.qq:{line}" for line in (15, 16, 14, 18)], (image, nested, lines[:4]))
    require(len(lines) == len(items) and not result.stderr, (image, lines, result.stderr))
    require(lines[4:6] == ["calls.qq:55", "calls.qq:54"], (image, runtime, lines[4:6]))
    cleanup_lines = {
        name: {line for (_, key), line in zip(cleanup, lines[6:], strict=True) if key == name}
        for name in ("touch", "Resource.close")
    }
    require(cleanup_lines == {"touch": {"calls.qq:45", "calls.qq:50"},
                              "Resource.close": {"calls.qq:44", "calls.qq:48"}}, (image, cleanup_lines))


def check_call_sites(image, source, rows):
    calls = decoded_calls(image, rows)
    for function, expected in rows.items():
        targets = {target for target, _ in expected}
        found = [(pc, target) for pc, target in calls[function] if target in targets]
        require([target for _, target in found] == [target for target, _ in expected], (image, function, found))
        locations = run("addr2line", "-s", "-e", image, *(hex(pc) for pc, _ in found), cwd=image.parent)
        actual = list(zip((target for _, target in found), locations.stdout.splitlines(), strict=True))
        wanted = [(target, f"{source}:{line}") for target, line in expected]
        require(actual == wanted and not locations.stderr, (image, function, actual, wanted, locations.stderr))


def check_optional(qq, root, runner, mode, flags):
    cases = (
        ("optional", {"choose": (("touch", 17), ("lookup", 16))}, "41\n52\n9\n", "42\n53\n", "lookup", 7, 16, 24),
        ("expanded", {"choose": (("touch", 18), ("indirect", 17)),
                      "coalesce": (("touch", 27), ("indirect", 26))}, "41\n88\n9\n41\n9\n", "42\n", "table", 6, 17, 33),
    )
    for case, rows, success, before_trap, leaf, leaf_line, call_line, main_line in cases:
        source = f"{case}.qq"
        image = root / f"{case}-{mode}"
        build = run(qq, "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-",
                    "-o", image, source, cwd=root)
        verified_artifact(build.stdout, image, TARGET, mode != "debug")
        check_call_sites(image, source, rows)
        if runner is None:
            continue
        guest = run(*runner, image, cwd=root)
        require((guest.stdout, guest.stderr) == (success, ""), (image, guest))
        trap = run(*runner, image, "trap", cwd=root, check=False)
        if mode == "profile-stripped":
            expected = "qq trap 0x01\n"
        elif mode == "profile":
            expected = f"qq trap 0x01 (assert) at {source}:{leaf_line}\n"
        else:
            expected = (f"qq trap 0x01 (assert)\n  in {leaf} ({source}:{leaf_line})\n"
                        f"  in choose ({source}:{call_line})\n  in main ({source}:{main_line})\n")
        require((trap.returncode, trap.stdout, trap.stderr) == (1, before_trap, expected), (image, trap, expected))


def check_predicates(qq, root, runner):
    source = ROOT / "tests/qq/a64_constant_predicate.qq"
    for mode in ("debug", "release"):
        image = root / f"predicates-{mode}"
        build = run(qq, "build", "-t", TARGET, f"--{mode}", "-g", "--verify-output", "--receipt", "-",
                    "-o", image, source, cwd=root)
        verified_artifact(build.stdout, image, TARGET, mode == "release")
        if mode == "debug":
            check_call_sites(image, source.name, {
                "_full": (("_wide", 7),), "_empty": (("_wide", 13),), "_check": (("_all", 31), ("_band", 33)),
                "_count": (("_pack", 45),), "_pack": (("_sparse", 40),),
            })
        else:
            calls = decoded_calls(image, ("_count", "_full", "_empty"))
            require(not any(calls.values()), (image, calls))
        if runner is not None:
            guest = run(*runner, image, cwd=root)
            require(not guest.stdout and not guest.stderr, (image, guest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    if not all(shutil.which(tool) for tool in ("readelf", "addr2line")):
        print("SKIP AArch64 ELF call lines, requires readelf and addr2line")
        return
    runner = direct_runner(TARGET, ROOT)
    os.environ.setdefault("QQ_STD", str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-a64-call-lines-") as temp:
        root = Path(temp).resolve()
        (root / "calls.qq").write_text(SOURCE)
        (root / "optional.qq").write_text(OPTIONAL_DIRECT)
        (root / "expanded.qq").write_text(OPTIONAL_INDIRECT)
        for mode, flags in (("profile", ("--profile",)),
                            ("profile-stripped", ("--profile", "--strip-traps")),
                            ("release-debug", ("--release", "-g"))):
            image = root / mode
            build = run(args.qq.resolve(), "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-",
                        "-o", image, "calls.qq", cwd=root)
            verified_artifact(build.stdout, image, TARGET, True)
            check_lines(image)
            if runner is not None:
                guest = run(*runner, image, cwd=root)
                require((guest.stdout, guest.stderr) == (RESULT, ""), (image, guest))
            check_optional(args.qq.resolve(), root, runner, mode, flags)
        check_optional(args.qq.resolve(), root, runner, "debug", ("-g",))
        check_predicates(args.qq.resolve(), root, runner)
    label = "native" if runner == () else " ".join(runner) if runner else "ELF inspection only"
    print(f"PASS AArch64 ELF call and cleanup lines ({label})")


if __name__ == "__main__":
    main()
