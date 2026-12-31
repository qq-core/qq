#!/usr/bin/env python3
"""Check which operation causes an inferred effect on a named function value."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from scfg_cutover_report import check_report

ROOT = Path(__file__).resolve().parents[1]
POINTER = "call(f fn(uint), addr uint): f(addr)\n"
CALLBACK = """import std/par
import std/str

struct Job: x uint
_handle_conn(job Job) uses io alloc sync:
 idx = str.find("hello", "e")
 if idx >= 0:
  n = idx as uint
  _ = n
 _ = job.x

run_server() uses io alloc sync:
 use sc = par.scope()
 sc.go(_handle_conn, Job{1}) !_: return

main() uses io alloc sync: run_server()
"""
REPAIRED = CALLBACK.replace("if idx >= 0:\n  n = idx as uint", "if n = idx:")
RECURSIVE = POINTER + """_convert(addr uint):
 if addr == 1: _worker(addr - 1)
 _ = addr as *byte
_worker(addr uint): _convert(addr)
main(): call(_worker, 0)
"""
DECLARED = POINTER + """_worker(addr uint) uses mem: _ = addr as *byte
main(): call(_worker, 0)
"""
BIG = "Big" + "0" * 4100
COMPACT = f"""struct {BIG}: value uint
enum Resp<T>: pair(a T,b T), End
Resp<T>.read_address_full<U>(x U,addr uint): _ = addr as *byte
probe(tag Resp<uint>,x {BIG}): tag.read_address_full(x,0)
"""
SIBLING = POINTER + """_worker(addr uint): _ = addr as *byte
main(addr uint):
 call(_worker, 0)
 _ = addr as *byte
"""
GLOBAL = """_worker(n uint): print_u(n)
mut callback = _worker
main() uses state: _ = callback
"""
ARRAY_POINTER = """call(f fn(*uint[6]), p *uint[6]): f(p)
_read(p *uint[6]): _ = p[0]
main():
 a uint[6] = [0, 0, 0, 0, 0, 0]
 call(_read, &a)
"""
FILE = "main.qq"
CAST = "unsafe cast requires mem"
OPTIONAL_CAST = "casting an optional to its value type requires mem. Use 'if x = opt:' to bind the value"


def diagnostic(code, line, col, msg, origin=None):
    row = {"level": "error", "code": code, "file": FILE, "line": line, "col": col, "msg": msg}
    if origin is not None:
        at, column, reason, *chain = origin
        row["origin"] = {"file": FILE, "line": at, "col": column, "reason": reason, "chain": chain}
    return row


def missing(name, line, *origin):
    return diagnostic("E105", line, 1, f"function '{name}' performs undeclared effect(s): mem", origin)


CASES = (
    ("read(opt ?uint) uint: uint(opt)\nwide(opt ?uint) word: opt as word\n",
     [missing("read", 1, 1, 23, OPTIONAL_CAST, "read"), missing("wide", 2, 2, 23, CAST, "wide")]),
    ("nothing(): return\nprobe(x ?uint,y ?f64):\n _=uint(x,1)\n _=y as f64\n _=uint(nothing())\n _=x as uint\n", [
        diagnostic("E111", 3, 4, "'uint' expects 1 argument(s), got 2"),
        diagnostic("E116", 4, 4, "cannot cast '?f64' to 'f64'"),
        diagnostic("E116", 5, 9, "cannot cast a void expression to 'uint'"),
        missing("probe", 2, 6, 4, OPTIONAL_CAST, "probe"),
    ]),
    ("frozen(p const *[]byte, x ?uint):\n _=bytes(*p)\n _=uint(x)\n"
     "mutable(p *[]byte, x ?uint):\n _=bytes(*p)\n _=uint(x)\n", [
        missing("frozen", 1, 2, 4, CAST, "frozen"),
        missing("mutable", 4, 6, 4, OPTIONAL_CAST, "mutable"),
    ]),
    ("call<T>(p const *[]byte,x ?uint):\n _=T<word>(*p)\n _=T<word>(uint(x))\nprobe(p const *[]byte): call<bytes>(p,none)\n", [
        diagnostic("E111", 2, 4, "non-generic call takes no type arguments"),
        diagnostic("E111", 3, 4, "non-generic call takes no type arguments"),
        missing("probe", 4, 3, 12, OPTIONAL_CAST, "probe", "call"),
        missing("call", 1, 3, 12, OPTIONAL_CAST, "call"),
    ]),
    (CALLBACK, [
        diagnostic("E116", 7, 5, "unwrap the optional with 'if x = opt:' or use '(opt ?? fallback)'"),
        missing("run_server", 12, 8, 7, OPTIONAL_CAST, "run_server", "_handle_conn"),
        missing("main", 16, 16, 28, "calling 'run_server' requires mem", "main"),
    ]),
    (REPAIRED, []),
    (ARRAY_POINTER, [missing("main", 3, 2, 24,
                             "raw pointer indexing requires mem. Here 'p[i]' selects a whole array. Use '(*p)[i]' for one element",
                             "main", "_read")]),
    (ARRAY_POINTER.replace("p[0]", "(*p)[0]"), []),
    (ARRAY_POINTER.replace("*uint[6]", "*uint").replace("&a)", "&a[0])"),
     [missing("main", 3, 2, 21, "raw pointer indexing requires mem", "main", "_read")]),
    (RECURSIVE, [missing("main", 6, 4, 6, CAST, "main", "_worker", "_convert")]),
    (DECLARED, [missing("main", 3, 3, 14, "taking '_worker' as a function pointer requires mem", "main")]),
    (DECLARED.replace("_worker", "__lam_user"), [
        missing("main", 3, 3, 14, "taking '__lam_user' as a function pointer requires mem", "main"),
    ]),
    (RECURSIVE.replace("_convert", "__clos_user"), [
        missing("main", 6, 4, 6, CAST, "main", "_worker", "__clos_user"),
    ]),
    (COMPACT, [
        missing("probe", 4, 3, 50, CAST, "probe", "Resp.read_address_full"),
        missing("Resp.read_address_full", 3, 3, 50, CAST, "Resp.read_address_full"),
    ]),
    (SIBLING, [missing("main", 3, 5, 6, CAST, "main")]),
    (GLOBAL, [diagnostic("E105", 2, 1, "global 'callback' initializer performs disallowed effect(s): io. "
                         "Initialize the value in a function with the required effects, then pass it where needed",
                         (2, 16, "taking '_worker' as a function pointer requires io"))]),
)


def check(tool, work, *, stage0):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    source = work / FILE
    for program, rows in CASES:
        source.write_text(program, encoding="utf-8")
        expected = {"ok": False, "errors": rows} if rows else {"ok": True}
        for mode in ("", "shadow", "cutover"):
            flags = [f"--safety-cfg-{mode}"] if mode else []
            result = subprocess.run(
                [tool, "check", "--json", *flags, FILE], cwd=work, env=settings,
                capture_output=True, text=True, timeout=25,
            )
            actual = json.loads(result.stdout)
            if mode == "shadow":
                shadow = actual.pop("safety_cfg_shadow", None)
                if not (isinstance(shadow, dict) and shadow.get("ok") is True
                        and shadow.get("replay_ok") is True and shadow.get("findings_count") == 0
                        and shadow.get("findings") == []):
                    raise AssertionError((tool, mode, program, shadow))
            elif mode == "cutover":
                check_report(actual, result.returncode, require_solver_work=True)
                marker = actual.pop("safety_cfg_cutover")
                if marker["frontend_ok"] != (not rows):
                    raise AssertionError((tool, mode, program, marker))
            allowed_stderr = ("", "Safety CFG shadow passed\n") if stage0 and mode == "shadow" else ("",)
            if result.stderr not in allowed_stderr:
                raise AssertionError((tool, mode, program, result.stderr))
            if (result.returncode, actual) != (int(bool(rows)), expected):
                raise AssertionError((tool, mode, program, expected, actual))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    seed, host = args.qqc.resolve(), args.qq.resolve()
    if seed.samefile(host):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    with tempfile.TemporaryDirectory(prefix="qq-fn-value-origin-") as tmp:
        check(seed, Path(tmp), stage0=True)
        check(host, Path(tmp), stage0=False)
    print(f"PASS {len(CASES) * 3} paired named function value cases")
