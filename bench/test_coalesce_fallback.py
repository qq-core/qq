#!/usr/bin/env python3
"""Exercise early exits from an optional fallback in both compilers."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BUILTIN_EXIT = """struct Row: a, b, c uint
read(value ?Row) Row uses io: value ?? exit(23)
main() uint uses io:
 defer print_u(99)
 row=read(Row{3,5,8})
 if row.a+row.b+row.c!=16: return 98
 _=read(none)
 97
"""
BUILTIN_PANIC = """read(value ?uint) uint uses panic: value ?? FALLBACK
main() uint uses panic:
 if read(9)!=9: return 98
 read(none)
"""
CONDITIONAL_EXIT = """struct Row: a, b, c uint
read(value ?Row, arm uint) Row uses io panic:
 value ?? (if arm==0: trap() elif arm==1: assert(false) else: exit(23))
nested(value ?uint, a,b bool) uint uses io panic:
 value ?? (if a { (if b: trap() else: assert(false)) } else {
  if b { assert(false) } else { exit(23) }
 })
main() uint uses io panic:
 defer print_u(99)
 row=read(Row{3,5,8},ARM)
 if row.a+row.b+row.c!=16 || nested(5,true,false)!=5: return 98
 _=read(none,ARM)
 97
"""
SHADOWED_VALUE = """read(value ?uint) uint:
 exit=|| 41
 value ?? exit()
choose(value ?uint, yes bool) uint uses panic:
 trap=|| 42
 value ?? (if yes: trap() else: assert(false))
main() uint uses panic:
 if read(none)!=41 || choose(9,false)!=9: return 98
 choose(none,true)
"""

RUNTIME = """import std/str

step(out *uint, digit uint) uint:
 *out=*out*10+digit
 digit
present(out *uint, yes bool) ?uint:
 _=step(out,2)
 if yes: 7 else: none
sum(a,b,c uint) uint: a+b+c
add(a,b uint) uint: a+b
read(out *uint, yes bool) uint:
 defer _=step(out,5)
 value=present(out,yes) ?? return 3
 sum(step(out,1), value, step(out,4))
fail_read(n ?uint) uint!missing: add(n ?? fail missing,1)
choose(n ?uint) uint: (n ?? return 2+3)*2
normal(n ?uint) bool: n ?? 3 == 3
zero(n ?uint) uint: n ?? 41
guard(n ?bool, out *uint):
 if n ?? return:
  *out=8
guard_braced(n ?bool, out *uint) {
 if n ?? return { *out=9 }
}
struct Pair: n uint
pair(p ?Pair) Pair: p ?? return .{10}
part(s str, start ?uint, out *uint):
 v=s[start ?? return ..2]
 *out=v.len
get(i uint) ?uint: if i==1: none else: i+1
gate(i uint) ?bool: if i==1: none else: true
scan(out *uint, use_break bool) uint:
 n=0
 for i..3:
  defer *out+=1
  if use_break:
   n=n*10+add(get(i) ?? break,0)
  else:
   n=n*10+(get(i) ?? continue)
 n
loop_header() uint:
 n=0
 for i..3:
  while gate(i) ?? break: break
  n++
 n
buffer(yes bool) ?str.Buf uses alloc:
 if !yes: return none
 str.repeat("x",4)
count(yes bool) uint uses alloc:
 use b=buffer(yes) ?? return 5
 b.len

main() uint uses alloc panic:
 out=0
 assert(read(&out,true)==12 && out==2145)
 out=0
 assert(read(&out,false)==3 && out==25)
 assert((fail_read(none) !missing: 8)==8)
 assert((fail_read(6) !missing: 8)==7)
 assert(choose(3)==6 && choose(none)==5)
 assert(normal(none) && !normal(4))
 assert(zero(0)==0 && zero(none)==41)
 out=0
 guard(none,&out)
 assert(out==0)
 guard(true,&out)
 assert(out==8)
 guard_braced(none,&out)
 assert(out==8)
 guard_braced(true,&out)
 assert(out==9)
 assert(pair(none).n==10 && pair(Pair{11}).n==11)
 part("ab",none,&out)
 assert(out==9)
 part("ab",0,&out)
 assert(out==2)
 out=0
 assert(scan(&out,false)==13 && out==3)
 out=0
 assert(scan(&out,true)==1 && out==2)
 assert(loop_header()==1)
 assert(count(true)==4 && count(false)==5)
 0
"""
BRACED = """add(a,b uint) uint: a+b
step(out *uint) uint:
 *out+=1
 3
fail_read(x ?uint, out *uint) uint!bad:
 add(x ?? {
  _=step(out)
  fail bad
 },step(out))
item(i uint) ?uint:
 if i==1: return none
 2+3*i/2
scan(out *uint, stop bool) uint:
 total=0
 for i..3:
  defer _=step(out)
  x=item(i)
  if stop:
   total+=x ?? { break }
  else:
   total+=x ?? { continue }
 total
struct Pair: n uint
record(x ?Pair, immediate bool) Pair:
 x ?? .{
  n=if immediate { return Pair{11} } else { 7 }
 }
choose(x ?Pair) Pair: x ?? { return .{n=13} }
record_guard(x ?Pair, n ?uint) Pair: (x ?? .{ n=n ??
 return Pair{12} })
record_else(x ?Pair, n ?uint) Pair: (x ?? .{ n=n else
 return Pair{18} })
record_inline_if(x ?Pair, n uint) Pair: (x ?? .{ n=if n==0:
 return Pair{19} else: n })
record_read(reject bool) uint!bad:
 if reject: fail bad
 8
record_catch(x ?Pair, reject bool) Pair: (x ?? .{ n=record_read(reject) catch
 return Pair{20} })
record_match(x ?Pair, early bool) Pair: (x ?? .{ n=if early: match early: _ =>
 return Pair{21} else: 8 })
guard(n ?bool, out *uint) {
 if n ?? return { return }
 *out=14
}
guard_exit(n ?bool) uint:
 if n ?? { return 15 } { return 16 }
 17
main() uint uses panic:
 out=0
 assert((fail_read(none,&out) !bad: 7)==7 && out==1)
 assert((fail_read(2,&out) !bad: 7)==5 && out==2)
 out=0
 assert(scan(&out,true)==2 && out==2)
 out=0
 assert(scan(&out,false)==7 && out==3)
 assert(record(none,false).n==7 && record(none,true).n==11)
 assert(record(Pair{9},true).n==9 && choose(none).n==13 && choose(Pair{9}).n==9)
 assert(record_guard(none,none).n==12 && record_guard(none,8).n==8)
 assert(record_else(none,none).n==18 && record_else(none,8).n==8)
 assert(record_inline_if(none,0).n==19 && record_inline_if(none,8).n==8)
 assert(record_catch(none,true).n==20 && record_catch(none,false).n==8)
 assert(record_match(none,true).n==21 && record_match(none,false).n==8)
 guard(none,&out)
 guard(true,&out)
 assert(out==3)
 guard(false,&out)
 assert(out==14)
 assert(guard_exit(none)==15 && guard_exit(true)==16 && guard_exit(false)==17)
 0
"""
BRACE_MISTAKE = """import std/str
reject(out *str.Buf)!missing uses alloc:
 out.push("missing")
 fail missing
read(x ?str,out *str.Buf) str!missing uses alloc:
 x ?? { reject(out)? }
"""
BRACE_REPAIR = BRACE_MISTAKE.replace("reject(out)? }", "reject(out)?; fail missing }") + """value(x ?uint) uint: x ?? 17
main() uses alloc panic:
 assert(value(none)==17)
 out=str.buf_new()
 assert((read("present",&out) !missing: "bad")=="present" && out.len==0)
 assert((read(none,&out) !missing: "caught")=="caught" && out.as_str()=="missing")
"""
PAYLOAD = """add(a,b uint) uint: a+b
read(n ?uint) uint!bad(uint): add(n ?? fail bad(add(3,4)),1)
braced(n ?uint) uint!bad(uint): add(n ?? { fail bad(add(3,4)) },1)
handle(n ?uint) uint: read(n) !bad(value): value
handle_braced(n ?uint) uint: braced(n) !bad(value): value
"""
LITERAL_NONE = """import std/str
struct Box<T>: value T
empty<T>() Box<T>: Box<T>{}
record() ?Box<str>: none ?? empty()
blank() ?str: none ?? none
empty_inner() ? ?uint: none ?? none
choose_outer(flag bool) ?uint: none ?? (if flag: none else: 17)
choose_inner(flag bool) ? ?uint: none ?? (if flag: none else: 17)
keep_outer(v ? ?uint) ? ?uint: none ?? v
step(n *uint,v ?uint) ?uint:
 *n+=1
 v
choose(n *uint,v ?uint) ?uint: none ?? step(n,v)
owned(v ?str.Buf) ?str.Buf uses alloc: none ?? v
leave() ?uint: none ?? return 41
main() uint uses alloc panic:
 assert(blank()==none && leave()==41)
 item=record() ?? return 1
 assert(item.value.len==0)
 a=empty_inner() ?? return 2
 b=choose_inner(true) ?? return 3
 c=choose_inner(false) ?? return 4
 assert(a==none && b==none && c==17)
 assert(choose_outer(true)==none && choose_outer(false)==17)
 assert(keep_outer(none)==none)
 n=0
 assert(choose(&n,none)==none && n==1)
 assert(choose(&n,17)==17 && n==2)
 assert(owned(none)==none)
 use text=owned(str.buf_from("ready")) ?? return 5
 assert(text.len==5)
 0
"""
VEC_GET = """import std/vec
get(xs const *vec.Vec<uint>, i,d uint) uint: xs.get(i) ?? d
main() uses alloc panic:
 xs=vec.new<uint>()
 assert(get(&xs,0,41)==41)
 xs.push(7)
 xs.push(9)
 assert(get(&xs,0,41)==7)
 assert(get(&xs,1,41)==9)
 assert(get(&xs,2,41)==41)
"""
FALLIBLE_VEC_GET = """import std/vec
borrow(xs const *vec.Vec<uint>, ok bool) const *vec.Vec<uint>!failed:
 if !ok: fail failed
 xs
get(xs const *vec.Vec<uint>, i,d uint, ok bool) uint!failed:
 borrow(xs,ok)?.get(i) ?? d
main() uses alloc panic:
 xs=vec.new<uint>()
 assert((get(&xs,0,41,true) !failed: 88)==41)
 xs.push(7)
 assert((get(&xs,0,41,true) !failed: 88)==7)
 assert((get(&xs,0,41,false) !failed: 88)==88)
"""
OWNED_VEC_GET = """import std/vec
import std/str
pick(xs const *vec.Vec<str.Buf>, i uint) str.Buf uses alloc:
 xs.get(i) ?? str.buf_new()
"""
OWNED_VEC_BORROW = """import std/vec
import std/str
length(xs const *vec.Vec<str.Buf>, i uint) uint:
 if b=xs.at(i): b.len else: 41
main() uses alloc panic:
 xs=vec.new<str.Buf>()
 assert(length(&xs,0)==41)
 xs.push(str.buf_from("abc"))
 assert(length(&xs,0)==3)
 assert(length(&xs,1)==41)
"""
TEMP_VEC_FACTORY = """import std/vec
import std/str
make() vec.Vec<str.Buf> uses alloc:
 xs=vec.new<str.Buf>()
 xs.push(str.buf_from("kept"))
 xs
"""
TEMP_VEC_GET = TEMP_VEC_FACTORY + """pick(i uint) str.Buf uses alloc: make().get(i) ?? str.buf_new()
"""
TEMP_VEC_BORROW = TEMP_VEC_FACTORY + """pick(i uint) uint uses alloc:
 xs=make()
 if p=xs.at(i): p.len else: 41
main() uses alloc panic:
 assert(pick(0)==4)
 assert(pick(1)==41)
"""
POINTER_VEC_GET = """import std/vec
pick(xs const *vec.Vec<*uint>, i uint, d *uint) *uint:
 xs.get(i) ?? d
"""
SHADOWED_VEC_GET = """struct Vec<T>: value T
Vec<T>.get(i uint) T: self.value
f(xs const *Vec<str>) str: xs.get(0) ?? ""
"""
INVALID = (
    ("no_loop", "f(x ?uint) uint: x ?? break\n", "E119", "'break' requires an enclosing loop"),
    ("no_loop_continue", "f(x ?uint) uint: x ?? continue\n", "E119", "'continue' requires an enclosing loop"),
    ("no_loop_braced", "f(x ?uint) uint: x ?? { break }\n", "E119", "'break' requires an enclosing loop"),
    ("missing_value", "f(x ?uint) uint: x ?? return\n", "E116", "missing return value"),
    ("missing_tag", "add(a,b uint) uint: a+b\nf(x ?uint) uint!bad: add(x ?? fail,1)\n", "E011", "expected error tag"),
    ("unhandled_error", "f(x ?uint) ?uint!bad: if x==none: fail bad else: x\ng(x ?uint) uint: f(x) ?? return 8\n",
     "E112", "unhandled error"),
    ("defer", "f(x ?uint):\n defer { _=(x ?? return) }\n", "E116", "inside a 'defer' block"),
    ("returning_void", "wait() {}\nf(x ?uint) uint: x ?? wait()\n", "E116", "got 'void'"),
    ("shadowed_trap", "trap() {}\nf(x ?uint) uint: x ?? trap()\n", "E116", "got 'void'"),
    ("assert_variable", "f(x ?uint, ok bool) uint uses panic: x ?? assert(ok)\n", "E116", "got 'void'"),
    ("conditional_returning_void", "wait() {}\nf(x ?uint, yes bool) uint uses panic: x ?? (if yes: trap() else: wait())\n",
     "E116", "got 'void'"),
    ("conditional_shadowed_trap", "noop() {}\nf(x ?uint, yes bool) uint uses panic:\n trap=|| noop()\n"
     " x ?? (if yes: assert(false) else: trap())\n", "E116", "got 'void'"),
    ("conditional_assert_variable", "f(x ?uint, yes,ok bool) uint uses panic: x ?? (if yes: trap() else: assert(ok))\n",
     "E116", "got 'void'"),
    ("conditional_incomplete", "f(x ?uint, a,b bool) uint uses panic: x ?? (if a: trap() elif b: assert(false))\n",
     "E116", "got 'void'"),
    ("conditional_nested_incomplete", "f(x ?uint, a,b bool) uint uses panic: x ?? (if a: (if b: trap()) else: assert(false))\n",
     "E116", "got 'void'"),
    ("conditional_nested_match", "struct Row: a,b,c uint\nf(x ?Row, yes,key bool) Row uses panic:\n"
     " x ?? (if yes { match key {\n  true => trap()\n  false => assert(false)\n } } else { trap() })\n",
     "E116", "got 'void'"),
    ("non_optional", "f(x uint) uint: x ?? 41\n", "E116", "left operand of '??' must be optional, got 'uint'"),
    ("non_optional_inferred_return", "f<T>(n T): n ?? 41\nmain() uint: f(0)\n",
     "E116", "left operand of '??' must be optional, got 'uint'"),
    ("non_optional_global", "mut a=0 ?? 41\nmain() uint uses state: a\n", "E116", "left operand of '??' must be optional, got 'uint'"),
    ("non_optional_exit", "f(x uint) uint uses io: x ?? exit(23)\n", "E116", "left operand of '??' must be optional, got 'uint'"),
    ("unresolved_left", "f() uint: missing ?? 41\n", "E108", "undefined identifier 'missing'"),
    ("builtin_effect", "f(x ?uint) uint: x ?? exit(23)\n", "E105", "undeclared effect(s): io"),
    ("builtin_argument", 'f(x ?uint) uint uses io: x ?? exit("bad")\n', "E116", "argument 1 of 'exit'"),
    ("builtin_compile_error", 'f(x ?uint) uint: x ?? comptime_error("missing value")\n', "E116", "missing value"),
)


def run(exe: Path, source: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), *args, source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )


def check_builtin_fallbacks(exe: Path, root: Path, targets: tuple[str, ...]) -> None:
    cases = (
        ("builtin_exit", BUILTIN_EXIT, 23, None),
        ("builtin_trap", BUILTIN_PANIC.replace("FALLBACK", "trap()"), 1, 4),
        ("builtin_assert", BUILTIN_PANIC.replace("FALLBACK", "assert(false)"), 1, 1),
        ("conditional_trap", CONDITIONAL_EXIT.replace("ARM", "0"), 1, 4),
        ("conditional_assert", CONDITIONAL_EXIT.replace("ARM", "1"), 1, 1),
        ("conditional_exit", CONDITIONAL_EXIT.replace("ARM", "2"), 23, None),
        ("shadowed_value", SHADOWED_VALUE, 42, None),
    )
    for name, text, expected, trap in cases:
        source = root / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        for target in targets:
            proc = run(exe, source, "run", "-t", target)
            if trap is None:
                assert (proc.returncode, proc.stdout, proc.stderr) == (expected, "", ""), (exe, target, name, proc)
            else:
                report = re.search(r"^(?:qq trap|qqc \[[^]]+\]: trapped with code) (0x[0-9a-f]+|[0-9]+)\b", proc.stderr, re.M)
                code = int(report[1], 0) if report else None
                assert (proc.returncode, proc.stdout, code) == (expected, "", trap), (exe, target, name, proc)


def check_non_optional_left(compilers: tuple[Path, Path], root: Path) -> None:
    message = "left operand of '??' must be optional, got"
    trap = ". Vec.get traps out of bounds."
    copy = f"{trap} Use 'v?[i]' for an optional copy"
    grouped = f"{trap} Use '(v?)?[i]' for an optional copy"
    borrow = f"{trap} Use 'if p=v.at(i):' to borrow the element. Bind a temporary Vec to a local first"
    cases = (
        ("vec_get", VEC_GET, 2, 46, f"{message} 'uint'{copy}"),
        ("fallible_vec_get", FALLIBLE_VEC_GET, 6, 2, f"{message} 'uint'{grouped}"),
        ("owned_vec_get", OWNED_VEC_GET, 4, 2, f"{message} 'Buf'{borrow}"),
        ("temporary_vec_get", TEMP_VEC_GET, 7, 34, f"{message} 'Buf'{borrow}"),
        ("pointer_vec_get", POINTER_VEC_GET, 3, 2, f"{message} '*uint'{borrow}"),
        ("shadowed_vec_get", SHADOWED_VEC_GET, 3, 28, f"{message} 'str'"),
    )
    for name, text, line, col, msg in cases:
        source = root / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        expected = [{"level": "error", "code": "E116", "file": source.name, "line": line, "col": col, "msg": msg}]
        for mode in ((), ("--safety-cfg-cutover",)):
            errors = []
            for exe in compilers:
                proc = run(exe, source, "check", *mode, "--json")
                report = json.loads(proc.stdout)
                primary = [e for e in report["errors"] if e["msg"].startswith(message)]
                assert (proc.returncode, report["ok"], primary, proc.stderr) == (1, False, expected, ""), (exe, mode, proc)
                errors.append(report["errors"])
            assert errors[0] == errors[1], (name, mode, errors)
    repairs = (
        ("vec_index", VEC_GET.replace("xs.get(i)", "xs?[i]")),
        ("fallible_vec_index", FALLIBLE_VEC_GET.replace("borrow(xs,ok)?.get(i)", "(borrow(xs,ok)?)?[i]")),
        ("vec_borrow", OWNED_VEC_BORROW),
        ("temporary_vec_borrow", TEMP_VEC_BORROW),
    )
    for name, text in repairs:
        source = root / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        for exe in compilers:
            proc = run(exe, source, "check", "--safety-cfg-cutover", "--json")
            assert (proc.returncode, json.loads(proc.stdout)["ok"], proc.stderr) == (0, True, ""), (exe, proc)
            proc = run(exe, source, "run", "-t", "interp")
            assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", ""), (exe, proc)


def check_brace_diagnostic(compilers: tuple[Path, Path], root: Path) -> None:
    source = root / "braced_fallback.qq"
    message = "'??' needs a fallback value or a braced block with a direct exit such as 'fail tag'"
    value = "value(x ?uint) uint: x ?? {17}"
    fields = ("fields(x ?uint) uint: x ?? {1,2}", "named(x ?uint) uint: x ?? {n=1}",
              'wrong(x ?uint) uint: x ?? {"str"}')
    sites = [(6, 7, message), (7, value.index("{") + 1, message + ". For a value, remove the braces")]
    sites.extend((i, expr.index("{") + 1, message) for i, expr in enumerate(fields, 8))
    expected = [{"level": "error", "code": "E116", "file": source.name, "line": line, "col": col, "msg": msg}
                for line, col, msg in sites]
    source.write_text(BRACE_MISTAKE + "\n".join((value, *fields)) + "\n", encoding="utf-8")
    for mode in ((), ("--safety-cfg-cutover",)):
        for exe in compilers:
            proc = run(exe, source, "check", *mode, "--json")
            report = json.loads(proc.stdout)
            if (proc.returncode, report["ok"], report["errors"], proc.stderr) != (1, False, expected, ""):
                raise AssertionError((exe, mode, proc))
    source.write_text(BRACE_REPAIR, encoding="utf-8")
    for exe in compilers:
        for target in ("interp", "native"):
            proc = run(exe, source, "run", "-t", target)
            if (proc.returncode, proc.stdout, proc.stderr) != (0, "", ""):
                raise AssertionError((exe, target, proc))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-coalesce-fallback-") as raw:
        root = Path(raw)
        compilers = (args.qqc.resolve(), args.qq.resolve())
        check_non_optional_left(compilers, root)
        check_brace_diagnostic(compilers, root)
        programs = []
        for name, text in (("runtime", RUNTIME), ("braced", BRACED), ("literal_none", LITERAL_NONE)):
            program = root / f"{name}.qq"
            program.write_text(text, encoding="utf-8")
            programs.append(program)
        payload = root / "payload.qq"
        payload.write_text(PAYLOAD, encoding="utf-8")
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for program in programs:
                for target in ("interp", "native"):
                    proc = run(exe, program, "run", "-t", target)
                    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", ""), (exe, target, program, proc)
            proc = run(exe, payload, "check", "--json")
            assert proc.returncode == 0 and json.loads(proc.stdout)["ok"], (exe, proc)
            for name, text, code, message in INVALID:
                source = root / f"{name}.qq"
                source.write_text(text, encoding="utf-8")
                proc = run(exe, source, "check", "--json")
                row = json.loads(proc.stdout)
                assert proc.returncode == 1 and not row["ok"], (exe, name, proc)
                assert [(e["code"], message in e["msg"]) for e in row["errors"]] == [(code, True)], (exe, name, row)
            targets = ("interp", "native", "c11") if exe == args.qqc.resolve() else ("interp", "native")
            check_builtin_fallbacks(exe, root, targets)
    print("PASS early coalescing exits in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
