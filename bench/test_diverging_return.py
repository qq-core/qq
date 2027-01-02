#!/usr/bin/env python3
"""Exercise return expressions that exit, trap or fail an assertion."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = (
    ("record", """struct Record: a, b, c uint
read(stop bool) Record uses io:
 if stop: return exit(19)
 .{3, 4, 5}
main() uint uses io:
 row = read(false)
 if row.a+row.b+row.c==12: _=read(true)
 99
""", 19),
    ("fallible", """import std/io

stop() uint!bad uses io:
 defer io.println("unexpected cleanup")
 return exit(29)
main() uint uses io: stop() !bad: 91
""", 29),
    ("optional", """struct Pair: a, b uint
read(stop bool) ?Pair uses panic:
 if stop: return trap()
 Pair{3, 4}
main() uint uses panic:
 if row=read(false): return row.a+row.b
 99
""", 7),
    ("later-local", """read(ok, side bool) uint uses panic ens ret==candidate:
 ok else return match side { true: trap(), false: trap() }
 candidate=17
 candidate
main() uint uses panic: read(true,false)
""", 17),
    ("structured-if", """struct Record: a, b, c uint
read(a, b bool) Record uses io panic:
 return if a: exit(31) elif b: trap() else: exit(32)
value(stop bool) uint uses io: return if stop: exit(33) else: 11
main() uint uses io panic:
 if value(false)==11: _=read(false, false)
 99
""", 32),
    ("structured-trust", """finish(stop bool) uint uses io panic:
 return trust {
  if stop: trap()
  else: exit(35)
  print_u(99)
 }
main() uint uses io panic: finish(false)
""", 35),
    ("match-trust", """struct Record: a, b, c uint
read(b bool) Record uses io:
 return trust {
  match b {
   true: exit(51)
   false: exit(53)
  }
  print_u(99)
 }
main() uint uses io: read(false).a
""", 53),
    ("match-enum", """enum Side:
 Left(value uint)
 Right(value uint)
read(s const *Side) uint uses io:
 return match s { .Left(v) | .Right(v): exit(v) }
main() uint uses io:
 s = Side.Right(43)
 read(&s)
""", 43),
    ("match-empty-wild", """enum Empty {}
read(e Empty) uint uses io panic:
 return match e { 1: trap(), _: exit(59) }
main() uint uses io panic mem: read(0 as Empty)
""", 59),
    ("match-fieldless-wild", """enum Side: Left, Right
read(s Side) uint uses io:
 return match s { .Left: exit(17), .Right: exit(19), _: exit(29) }
main() uint uses io mem: read(7 as Side)
""", 29),
    ("nested-return-fail", """struct Record: a, b, c uint
read(out *uint, ok bool) Record!bad:
 defer: *out=*out*10+1
 return if ok {
  defer { *out=*out*10+2 }
  return Record{3, 4, 5}
 } else {
  defer { *out=*out*10+3 }
  fail bad
 }
main() uint:
 a=0
 p=read(&a,true) !bad: return 90
 if a!=21: return 91
 b=0
 _=read(&b,false) !bad: { if b!=31 { return 92 } return p.a+p.b+p.c }
 99
""", 12),
    ("nested-match-return", """struct Record: a, b, c uint
read(key bool) Record:
 return match key {
  true: return Record{3, 4, 5}
  false: return Record{6, 7, 8}
 }
main() uint: read(false).c
""", 8),
    ("nested-trust-return", "read() uint: return trust { return 7 }\nmain() uint: read()\n", 7),
    ("discarded-branch-return", """read(b bool) uint uses io:
 return if b { _=exit(17) } else { _=exit(19) }
main() uint uses io: read(false)
""", 19),
    ("discarded-match-return", """struct Record: a, b, c uint
read(b bool) ?Record uses io:
 return match b {
  true: _=exit(31)
  false: _=exit(37)
 }
main() uint uses io:
 _=read(false)
 99
""", 37),
    ("discarded-trust-return", """read(b bool) uint uses io:
 return trust { _=match b { true: exit(41), false: exit(43) } }
main() uint uses io: read(false)
""", 43),
    ("nonbreaking-loop", """read(stop bool) uint uses io:
 return if stop {
  while true {
   while true: break
   exit(47)
  }
 } else { return 7 }
main() uint uses io:
 if read(false)!=7: return 99
 read(true)
""", 47),
    ("loop-transfers", """read(stop bool) uint:
 hits=0
 for i..3:
  hits+=1
  return if i==0 { continue } elif stop { break } else { return hits+20 }
 hits+10
main() uint:
 if read(true)!=12: return 99
 read(false)
""", 22),
    ("exit-helper", """import std/os
port(ok bool) int uses io:
 if ok: return 8080
 stop(37)
stop(code int) uses io: return os.exit(code)
main() int uses io:
 if port(true)!=8080: return 2
 port(false)
""", 37),
    ("inferred-argument", """id<T>(v T) T: v
stop(ok bool) uses io:
 _=id(if ok { return exit(23) } else { 1 })
 exit(31)
read(ok bool) uint uses io: stop(ok)
main() uint uses io: read(true)
""", 23),
    ("nested-exit-probe", """id<T>(v T) T: v
main() uint uses io:
 id(trust {
  if false: finish()
  else: id(trust { if false: exit(17) else: 7 })
 })
finish() uses io: exit(19)
""", 7),
    ("propagated-helper", """read(ok bool) uint!missing:
 if ok: return 17
 fail missing
recover(ok bool, count *uint) uint!reported(uint):
 defer: *count+=1
 n=read(ok) !missing: report(29)?
 n
report(code uint) !reported(uint): fail reported(code)
main() uint:
 n=0
 a=recover(true,&n) catch reported(code): code
 b=recover(false,&n) catch reported(code): code
 if n!=2||a!=17: return 99
 b
""", 29),
)
DIAGNOSTICS = (
    ("returning", "wait(): return\nf() uint: return wait()\n", "E116", "got 'void'"),
    ("shadowed", "trap() {}\nf() uint: return trap()\n", "E116", "got 'void'"),
    ("local", "f() uint:\n exit = || {}\n return exit()\n", "E116", "got 'void'"),
    ("assertion", "f(b bool) uint uses panic: return assert(b)\n", "E116", "got 'void'"),
    ("assert-true", "f() uint uses panic: return assert(true)\n", "E116", "got 'void'"),
    ("assert-shadowed", "f() uint:\n assert = |b bool| {}\n return assert(false)\n", "E116", "got 'void'"),
    ("comptime-error", 'f() uint: return comptime_error("unavailable here")\n', "E116", "unavailable here"),
    ("effect", "f() uint: return exit(17)\n", "E105", "undeclared effect(s): io"),
    ("argument", 'f() uint uses io: return exit("bad")\n', "E116", "argument 1 of 'exit'"),
    ("if-shadowed", "f(b bool) uint uses panic: return if b { trap = || {}; trap() } else { trap() }\n", "E116", "got 'void'"),
    ("if-incomplete", "f(b, c bool) uint uses panic: return if b: trap() elif c: trap()\n", "E116", "got 'void'"),
    ("if-void-arm", "wait() {}\nf(b, c bool) uint uses panic: return if b: trap() elif c: wait() else: trap()\n", "E116", "got 'void'"),
    ("if-effect", "f(b bool) uint: return if b: trap() else: exit(6)\n", "E105", "undeclared effect(s): io panic"),
    ("trust-defer", "f() uint uses panic: return trust { defer: trap() }\n", "E116", "got 'void'"),
    ("match-partial", "f(b bool) uint uses panic: return match b { true: trap() }\n", "E116", "got 'void'"),
    ("empty-default", "enum Empty {}\nf():\n e Empty\n _=e\n", "E133", "uninitialized variable 'e'"),
    ("empty-first-payload", "enum Empty<T> {}\nenum Item: Missing(Empty<uint>), Present\nmut G Item\n",
     "E133", "uninitialized global 'G'"),
    ("match-empty-tail", "enum Empty {}\nf(e Empty) uint: match e {}\n", "E116", "remaining match cases"),
    ("match-empty-pointer", "enum Empty {}\nf(e const *Empty) uint: match e { 1: return 7 }\n",
     "E116", "remaining match cases"),
    ("match-empty-literal", "enum Empty {}\nf(e const *Empty) uint uses panic: return match e { 1: trap() }\n", "E116", "got 'void'"),
    ("match-fieldless-cast", """enum Side: Left, Right
read(s Side) uint uses io:
 return match s { .Left: exit(17), .Right: exit(19) }
main() uint uses io mem: read(7 as Side)
""", "E116", "got 'void'"),
    ("match-shadowed", "f(b bool) uint uses panic: return match b { true: trap(), false { trap = || {}; trap() } }\n", "E116", "got 'void'"),
    ("match-effect", "f(b bool) uint: return match b { true: trap(), false: exit(29) }\n", "E105", "undeclared effect(s): io panic"),
    ("nested-return-void-arm", "wait() {}\nf(b bool) uint: return if b { return 4 } else { wait() }\n", "E116", "got 'void'"),
    ("nested-return-partial-match", "f(b bool) uint: return match b { true: return 4 }\n", "E116", "got 'void'"),
    ("nested-return-missing-value", "f(b bool) uint: return if b { return } else { return 4 }\n", "E116", "missing return value"),
    ("breakable-loop", "f(b bool) uint: return if b { while true { break } } else { return 4 }\n", "E116", "got 'void'"),
    ("conditional-loop", "f(b bool) uint: return if b { while b { continue } } else { return 4 }\n", "E116", "got 'void'"),
    ("discarded-shadowed", "f(b bool) uint uses panic: return if b { _=trap() } else { trap=|| {}; _=trap() }\n", "E116", "got 'void'"),
    ("discarded-partial-match", "f(b bool) uint uses panic: return match b { true: _=trap() }\n", "E116", "got 'void'"),
    ("discarded-catch-fallthrough", """ping(ok bool) !bad:
 if !ok: fail bad
read(ok bool) uint uses io:
 return trust { _=ping(ok) !bad: exit(17) }
""", "E116", "got 'void'"),
    ("discarded-unmatched-enum", """enum Side: Left, Right
read(s Side) uint uses io:
 return trust { _=match s { .Left: exit(17), .Right: exit(19) } }
main() uint uses io mem: read(7 as Side)
""", "E116", "got 'void'"),
    ("return-match-gap", """enum Side: Left, Right
read(s Side) uint:
 match s { .Left: return 17, .Right: return 19 }
main() uint uses mem: read(7 as Side)
""", "E116", "remaining match cases"),
    ("helper-match-gap", """enum Side: Left, Right
stop() uses io: exit(17)
read(s Side) uint uses io:
 match s { .Left: stop(), .Right: stop() }
main() uint uses io mem: read(7 as Side)
""", "E116", "remaining match cases"),
    ("return-in-helper-argument", """stop(ok bool) uses io: exit(if ok { return } else { 11 })
f(ok bool) uint uses io: stop(ok)
""", "E116", "must return a value"),
    ("caught-helper", """stop() !bad: fail bad
f() uint:
 stop() !bad: {}
""", "E116", "must return a value"),
    ("shadowed-exit-probe", """id<T>(v T) T: v
read(b bool) uint: id(trust { if b: exit() else: 7 })
exit() {}
""", "E116", "expression must produce a value"),
    ("indirect-helper", "f(done fn()) uint: done()\n", "E116", "must return a value"),
)
TRAP_RETURN = """struct Pair: a, b uint
read(stop bool) ?Pair uses panic:
 if stop: return trap()
 Pair{3, 4}
main() uint uses panic:
 _=read(true)
 99
"""
ASSERT_RETURN = """struct Record: a, b, c uint
read(stop bool) Record uses io:
 defer print_u(99)
 if stop: return assert(false)
 Record{3, 4, 5}
main() uint uses io: read(true).a
"""


def run(exe: Path, source: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [exe, *args, source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-diverging-return-") as directory:
        root = Path(directory)
        for name, text, code in RUNTIME:
            source = root / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                targets = ("interp", "native", "c11") if exe == args.qqc.resolve() else ("interp", "native")
                for target in targets:
                    result = run(exe, source, "run", "-t", target)
                    assert (result.returncode, result.stdout, result.stderr) == (code, "", ""), (exe, name, target, result)
        for name, text in (("trap-return", TRAP_RETURN), ("assert-return", ASSERT_RETURN)):
            source = root / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                targets = ("interp", "native", "c11") if exe == args.qqc.resolve() else ("interp", "native")
                for target in targets:
                    result = run(exe, source, "run", "-t", target)
                    trapped = result.stderr.startswith("qq trap ") or (result.stderr.startswith("qqc [") and "]: trapped with code 0x" in result.stderr)
                    assert (result.returncode, result.stdout, trapped) == (1, "", True), (exe, name, target, result)
                    if name == "assert-return":
                        assert_error = {"0x01", "0x1"}.intersection(result.stderr.split()) or result.stderr.startswith("qq trap 1 (assert)")
                        assert assert_error, (exe, name, target, result)
        for name, text, code, message in DIAGNOSTICS:
            source = root / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                result = run(exe, source, "check", "--json")
                row = json.loads(result.stdout)
                assert result.returncode == 1 and not row["ok"], (exe, name, result)
                assert [(err["code"], message in err["msg"]) for err in row["errors"]] == [(code, True)], (exe, name, row)
    print("PASS diverging returns in both compilers")


if __name__ == "__main__":
    main()
