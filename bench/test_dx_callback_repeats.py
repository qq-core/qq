#!/usr/bin/env python3
"""Check repeated named callback effect diagnostics in both compilers."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CALLBACK = """import std/fs
narrow(f Fn() bool) bool: f()
probe(path str) bool uses io:
 cb=|| _exists(path)
 _=narrow(cb)
 narrow(cb)
_exists(path str) bool: fs.exists(path)
"""
LOCAL_REPLAY = CALLBACK.replace("narrow(f Fn() bool) bool: f()\n", "").replace(
    " cb=", " narrow=|f Fn() bool| f()\n cb=").replace(" narrow(cb)\n", " _=unknown()\n narrow(cb)\n")
GENERIC = CALLBACK.replace("probe(path str)", "_probe<T>(path str, tag T)").replace(
    "import std/fs\n", "import std/fs\nprobe(p str) bool uses io: _probe(p,1)||_probe(p,true)\n")
GENERIC_EARLY = GENERIC.replace("cb=|| _exists(path)", "cb=|| fs.exists(path)").rsplit("_exists(", 1)[0]
GENERIC_MIXED = GENERIC_EARLY.replace(" narrow(cb)\n", " _=unknown()\n narrow(cb)\n") + 'audit() bool: fs.exists("a")\n'
DISTINCT_ORIGINS = """import std/fs
struct Left: path str
struct Right: path str
Left._exists() bool: fs.exists(path)
Right._exists() bool: fs.exists(path)
narrow(f Fn() bool) bool: f()
_probe<T>(value T) bool uses io:
 cb=|| value._exists()
 _=narrow(cb)
 narrow(cb)
probe(path str) bool uses io: _probe(Left{path})||_probe(Right{path})
"""
DISTINCT_BOUNDS = """import std/fs
struct Left: n uint
struct Right: n uint
Left.narrow(f Fn() bool) bool: f()
Right.narrow(f Fn() bool uses alloc) bool uses alloc: f()
_probe<T>(value T,path str) bool uses alloc io:
 cb=|| _exists(path)
 _=value.narrow(cb)
 value.narrow(cb)
probe(path str) bool uses alloc io: _probe(Left{1},path)||_probe(Right{1},path)
_exists(path str) bool: fs.exists(path)
"""
CLEANUP_ONLY = """struct Receipt: n uint
Receipt.close() uses io: print_u(n)
narrow(f Fn() uint) uint: f()
probe(n uint) uint uses io:
 cb=|| {
  r=Receipt{n}
  n
 }
 _=narrow(cb)
 narrow(cb)
"""
MIXED_CLEANUP = """import std/str
struct Receipt: n uint
Receipt.close() uses io: print_u(n)
left(f Fn() uint uses alloc) uint uses alloc: f()
right(f Fn() uint) uint: f()
probe(n uint,path str) uint uses alloc io:
 cb=|| {
  r=Receipt{n}
  b=str.buf_from(path)
  n+b.as_str().len
 }
 _=left(cb)
 right(cb)
"""
PRIVATE_HELPER_CLEANUP = MIXED_CLEANUP.replace(
    "  b=str.buf_from(path)\n  n+b.as_str().len", "  m=_size(path)\n  n+m"
).replace(" right(cb)\n", " _=right(cb)\n right(cb)\n") + "_size(path str) uint: str.buf_from(path).as_str().len\n"
PREFIX = "closure performs undeclared effect(s): io (callback permits "
PURE = PREFIX + "no enforced effects)"
ALLOC = PREFIX + "only alloc)"
TERMINAL_ERROR = re.compile(r"^main\.qq:(\d+):(\d+): error\[(E\d+)\]", re.MULTILINE)


def callback(line, col, origin_line, origin_col, chain, message=PURE,
             reason="calling 'fs.exists' requires io"):
    return dict(code="E105", file="main.qq", line=line, col=col, msg=message,
                origin=dict(file="main.qq", line=origin_line, col=origin_col, reason=reason, chain=chain))


def undefined(line):
    return dict(code="E108", file="main.qq", line=line, col=4, msg="undefined function 'unknown'")


def expected(cutover):
    audit_col = GENERIC_MIXED.index("audit() bool:") + len("audit() bool")
    audit = dict(code="E105", file="main.qq", line=9, col=1,
                 msg="function 'audit' performs undeclared effect(s): io",
                 origin=dict(file="main.qq", line=9, col=15, reason="calling 'fs.exists' requires io", chain=["audit"]),
                 fix=dict(line=9, p=[audit_col, audit_col], old="", new=" uses io"))
    effects = "alloc" if cutover else "alloc io"
    mixed = [callback(13, 8, 9, 5, ["closure"], PURE.replace("io (", effects + " ("),
                      "calling 'str.buf_from' requires alloc")]
    helper = [callback(line, col, 15, 23, ["closure", "_size"], PURE.replace("io (", effects + " ("),
                       "calling 'str.buf_from' requires alloc") for line, col in ((13, 10), (14, 8))]
    # Cutover already has an argument error when it would collect cleanup effects.
    if not cutover:
        cleanup = callback(7, 5, 8, 3, ["closure"], ALLOC, "implicit cleanup calling 'Receipt.close' requires io")
        mixed.append(cleanup)
        helper.append(cleanup)
    return {
        "private helper": (CALLBACK, [callback(5, 11, 7, 25, ["closure", "_exists"]),
                                      callback(6, 9, 7, 25, ["closure", "_exists"])]),
        "explicit callback annotation": (CALLBACK.replace("cb=||", "cb Fn() bool = ||"),
                                         [callback(4, 17, 7, 25, ["closure", "_exists"])]),
        "local callable and replay": (LOCAL_REPLAY, [callback(5, 11, 8, 25, ["closure", "_exists"]),
                                                     undefined(6), callback(7, 9, 8, 25, ["closure", "_exists"])]),
        "two generic instances": (GENERIC, [callback(6, 11, 8, 25, ["closure", "_exists"]),
                                            callback(7, 9, 8, 25, ["closure", "_exists"])]),
        "generic replay and independent edit": (GENERIC_MIXED, [callback(6, 11, 5, 8, ["closure"]),
                                                               callback(8, 9, 5, 8, ["closure"]),
                                                               undefined(7), undefined(7), audit]),
        "different generic origins": (DISTINCT_ORIGINS, [callback(line, col, origin_line, origin_col, ["closure", callee])
                                     for origin_line, origin_col, callee in ((4, 22, "Left._exists"), (5, 23, "Right._exists"))
                                     for line, col in ((9, 11), (10, 9))]),
        "different generic limits": (DISTINCT_BOUNDS, [callback(line, col, 11, 25, ["closure", "_exists"], message)
                                    for message in (PURE, ALLOC) for line, col in ((8, 17), (9, 15))]),
        "late implicit cleanup": (CLEANUP_ONLY, [callback(5, 5, 6, 3, ["closure"],
                                            reason="implicit cleanup calling 'Receipt.close' requires io")]),
        "early argument error and later cleanup": (MIXED_CLEANUP, mixed),
        "private helper and later cleanup": (PRIVATE_HELPER_CLEANUP, helper),
    }


def check(driver, flags, folder, name, source, want):
    (folder / "main.qq").write_text(source, encoding="utf-8")
    opts = dict(cwd=folder, text=True, capture_output=True, timeout=30,
                env={"QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"})
    cmd = [driver, "check", *flags, "main.qq"]
    result = subprocess.run([*cmd, "--json"], **opts)
    row = json.loads(result.stdout)
    found = [{k: v for k, v in d.items() if k != "level"} for d in row["errors"]]
    assert result.returncode == 1 and not row["ok"], (name, driver, flags, row)
    encode = lambda rows: Counter(json.dumps(d, sort_keys=True) for d in rows)
    assert encode(found) == encode(want), (name, driver, flags, found, want)

    terminal = subprocess.run(cmd, **opts)
    human = terminal.stdout + terminal.stderr
    assert terminal.returncode == 1 and "#callback:" not in human, (name, driver, flags, human)
    assert Counter(TERMINAL_ERROR.findall(human)) == Counter(
        (str(d["line"]), str(d["col"]), d["code"]) for d in want), (name, driver, flags, human)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-callback-repeats-") as temp:
        for cutover in (False, True):
            flags = ("--safety-cfg-cutover",) if cutover else ()
            for name, (source, want) in expected(cutover).items():
                for driver in (args.qqc, args.qq):
                    check(driver.resolve(), flags, Path(temp), name, source, want)
    print("PASS repeated callback errors, distinct origins and limits, and late cleanup")


if __name__ == "__main__":
    main()
