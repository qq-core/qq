#!/usr/bin/env python3
"""Execute typed error paths in both compilers and check their stack estimates."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


PROGRAM = """import other
type Read=bad(uint)|missing
mut trace=0
!perturb(n uint) uint: fail other(n)
struct Reader: key uint
struct Pair: a, b uint
Reader.get(n uint, mode byte=0) Pair!Read|bad(uint) uses state:
 defer:
  v=perturb(99) catch other(payload): payload
  if v==99: trace+=1
 if mode==1: fail missing
 mode!=0 else fail bad(n+key+trace)
 .{n,key}
Reader.relay(n uint, mode byte=0) Pair!bad(uint) uses state:
 get(n,mode) catch {missing: .{41,42}}?
validate(n uint) uint req (perturb(n) catch other(v): v)==n ens (perturb(ret) catch other(v): v)==ret: n
bump(n *uint) uint:
 *n+=1
 *n
send(n uint, stop bool) void!bad(uint):
 if stop: fail bad(bump(&n)+n)
main() uint uses state:
 zero=other.main() catch bad(v): v
 r=Reader{validate(zero)}
 a=r.relay(0) !bad(v): {
  q=r.relay(7) catch bad(w): .{w,0}
  .{v,q.a}
 }
 if a.a!=0 || a.b!=8 || trace!=2: return 1
 b=r.relay(mode=1,n=99) catch bad(v): .{v,0}
 if b.a!=41 || b.b!=42 || trace!=3: return 2
 c=r.relay(17,2) catch bad(v): .{v,0}
 if c.a!=17 || c.b!=0 || trace!=4: return 3
 d=perturb(0xffffffffffffffff) catch other(v): v
 if d!=0xffffffffffffffff: return 4
 seen=0
 send(60,true) !bad(v): {
  t=bump(&v)
  seen=t+v
 }
 if seen!=246: return 5
 send(0,false) catch bad(v): return 6
 0
"""

# A narrow relay handles the wide tags locally. A second call must leave the bound row intact.
MIXED = """struct Row: a uint,mark byte,b,c uint
enum Issue: Plain,Found(Row)
type Bad=missing|field(Row)|item(Issue)|path(str)|small(byte)|signed(i16)|fraction(f32)
mut seen=0
leaf(n uint) uint!Bad uses state:
 defer seen+=1
 if n==0: fail missing
 n!=1 else fail field(Row{1,2,3,4})
 if n==2: fail item(Issue.Found(Row{9,8,7,6}))
 if n==3: fail path("wide")
 if n==4: fail small(251)
 if n==5: fail signed(-1023)
 if n==6: fail fraction(3.25)
 50
code(r Row) uint: ((r.a*10+r.mark)*10+r.b)*10+r.c
pick(v Issue) uint: match v {.Found(r): code(r),.Plain: 0}
relay(n uint) uint!small(byte)|signed(i16)|fraction(f32) uses state:
 leaf(n) catch {
  missing: 10
  field(r): {
   q=leaf(2) catch {item(v): pick(v),_: 0}
   code(r)+q
  }
  item(v): pick(v)
  path(s): if s=="wide": 4 else: 0
 }?
main() uses state:
 expect=[10,11110,9876,4,251,1023,325,50]
 for i..expect.len:
  n=relay(i) catch {
   small(v): v
   signed(v): (-v) as uint
   fraction(v): (v*100) as uint
  }
  assert(n==expect[i])
 assert(seen==9)
"""

# Record cleanup order through a move, an arm defer, a wildcard and discarded calls.
OWNED = """import std/str
import std/vec
mut log=0
struct Item: id uint
Item.close() uses state: log=log*10+id
type Parse=eof|bad(Item)|msg(str.Buf)|nums(vec.Vec<uint>)
read(n uint) uint!Parse uses alloc:
 if n==0: fail eof
 if n==1: fail bad(Item{n})
 if n==2: fail msg(str.buf_from("details"))
 if n==3: fail nums(vec.from<uint>([5,6,7]))
 n!=4 else fail bad(Item{4})
 n
relay(n uint) uint!msg(str.Buf)|data(vec.Vec<uint>)|moved(Item) uses alloc state:
 read(n) catch {
  eof: 0
  bad(t): {
   if t.id==4: fail moved(t)
   defer: log=log*10+7
   t.id
  }
  nums(xs): fail data(xs)
 }?
main() uses alloc state:
 for i..6:
  n=relay(i) catch {
   moved(t): {assert(log==71);t.id}
   msg(b): {assert(b.as_str()=="details");2}
   data(v): {assert(v.len==3&&v[2]==7);v.len}
  }
  assert(n==i)
 assert(log==714)
 a=read(1) catch {bad: log,_: 0}
 b=read(4) catch _ as tag: {assert(tag=="bad");log}
 assert(a==7141&&b==71414)
 _=read(1)
 _=read(2) !_: 0
 _=read(3)
 assert(log==714141)
"""

# A result can pass through a parameter, a postcondition and an error.
CONTRACT = """mut log=0
struct M: id uint
M.close() uses state: log=log*10+id
ok(valid bool) bool!stop:
 if !valid: fail stop
 true
send(x M,i uint) M!stop|bad(M) uses state req ok(i!=0)? ens (if i==1 { fail bad(ret) } else { true }) ens ok(i!=2)?:
 defer assert(log==(if i==2: 4 else: 0))
 x
struct Pair: a,b M
next() bool!value(M): fail value(M{7})
rewrite(x Pair) Pair uses state req (next() catch value(m): {x.a=m;true}): x
drain() uses state:
 p=rewrite(Pair{M{1},M{2}})
 assert(log==1&&p.a.id==7&&p.b.id==2)
main() uses state:
 drain()
 assert(log==127)
 for i..4:
  log=0
  v=send(M{4},i) catch {bad(item): item,stop: M{7}}
  closed=i==0||i==2
  assert(log==(if closed: 4 else: 0))
  v.close()
  assert(log==(if closed: 47 else: 4))
"""

EXAMPLES = """/// ```qq test
/// import std/str
/// detail() uint!msg(str.Buf) uses alloc: fail msg(str.buf_from("note"))
/// read(n uint) uint!bad(uint): fail bad(n)
/// test "typed example":
///  seen=read(43) catch bad(v): v
///  length=detail() catch msg(b): b.len
///  assert(seen==43&&length==4)
/// ```
read(n uint) uint!bad(uint): fail bad(n)
test "typed value":
 seen=read(42) catch bad(v): v
 assert(seen==42)
"""


def check(compiler, source, *args, error=None):
    command = [compiler, *args, source]
    result = subprocess.run(command, text=True, capture_output=True, timeout=45)
    output = result.stdout + result.stderr
    if error is None:
        assert result.returncode == 0 and not output, (command, result.returncode, output)
    else:
        assert result.returncode == 1 and error in output, (command, result.returncode, output)


def host_entries(source, compilers):
    # An initializer consumes one payload and moves a second one into a global.
    source.write_text("""struct M: id uint
M.close(): assert(id==42)
read() uint!bad(M): fail bad(M{42})
get() M!bad(M): fail bad(M{42})
mut n=read() catch bad(m): m.id
mut value=get() catch bad(m): m
main() uses state:
 assert(n==42&&value.id==n)
 value.close()
""")
    for compiler in compilers:
        for target in ("interp", "native"):
            check(compiler, source, "run", "-t", target, "--release", "--warn-leaks")

    # The host closes the escaping value after defers that use the same type.
    source.write_text("""struct M: id uint
M.close() uses io: print_u(id)
read(i uint) uint!one(M)|two(M):
 if i==1: fail one(M{1})
 fail two(M{2})
!main() uint uses io:
 defer _=read(2) catch _: 0
 read(1)?
""")
    for compiler in compilers:
        for target in ("interp", "native"):
            cmd = [compiler, "run", "-t", target, "--release", "--warn-leaks", source]
            result = subprocess.run(cmd, text=True, capture_output=True, timeout=45)
            assert (result.returncode, result.stdout) == (1, "2\n1\n") and "one" in result.stderr, result

    source.write_text("""import std/str
read() uint!bad(str.Buf) uses alloc: fail bad(str.buf_from("details"))
test "first": assert(true)
test "second":
 _=read()?
test "third": assert(true)
""")
    for compiler in compilers:
        cmd = [compiler, "test", "-t", "interp", "--json", "--warn-leaks", source]
        result = subprocess.run(cmd, text=True, capture_output=True, timeout=45)
        report = json.loads(result.stdout)
        cases = report["cases"]
        assert result.returncode == 1 and report["passed"] == 2 and report["failed"] == 1, report
        assert [c["name"] for c in cases] == ["first", "second", "third"] and not cases[1]["ok"], report
        if compiler == compilers[1]:
            assert cases[1]["detail"].endswith("main.qq:5"), report


def verify(source, compilers):
    host_entries(source, compilers)
    # The entry point is selected by function identity across modules.
    (source.parent / "other.qq").write_text("main() uint!bad(uint): fail bad(0)\n")
    source.write_text(PROGRAM)
    for compiler in compilers:
        check(compiler, source, "run", "-t", "interp")
        check(compiler, source, "run", "-t", "native")
        check(compiler, source, "run", "-t", "native", "--release")

    for program in (MIXED, OWNED, CONTRACT):
        source.write_text(program)
        for compiler in compilers:
            strict = ["--strict-borrows"] if compiler == compilers[1] else []
            check(compiler, source, "run", "-t", "interp", "--warn-leaks", *strict)
            check(compiler, source, "run", "-t", "native", "--release", "--warn-leaks")

    # A successful contract must preserve the owner for the body or its caller.
    for clause in ("ens take(ret)", "req (read() catch _: take(x))", "ens (read() catch _: take(x))"):
        source.write_text(f"""struct M: id uint
M.close(): assert(id==42)
take(m M) bool: m.id==42
read() bool!bad(M): fail bad(M{{42}})
send(x M) M {clause}: x
main():
 x=send(M{{42}})
 x.close()
""")
        for compiler in compilers:
            check(compiler, source, "check", error="E123")

    # Closing an element through a pointer must never disarm cleanup of the whole result.
    for tail in ("true", "fail stop"):
        source.write_text(f"""import std/str
import std/vec
get() Vec<str.Buf>!stop uses alloc ens (if true {{p=&ret[0];p.close();{tail}}} else {{true}}):
 v=vec.new<str.Buf>()
 v.push(str.buf_from("one"))
 v
main() uses alloc: _=get() catch stop: return
""")
        for compiler in compilers:
            check(compiler, source, "check", error="cannot manually close element borrowed from 'ret'")

    # A partial move in a failing postcondition prevents cleanup of the result.
    source.write_text("""struct M: id uint
M.close(): assert(id>0)
struct Pair: a,b M
send(x Pair,i bool) Pair!bad(uint) ens ret.b.id>0 ens (if i {ret.a.close();fail bad(2)} else {true}): x
main(): return
""")
    for compiler in compilers:
        cmd = [compiler, "check", "--json", source]
        result = subprocess.run(cmd, text=True, capture_output=True, timeout=45)
        error, = json.loads(result.stdout)["errors"]
        assert result.returncode == 1 and error["code"] == "E123" and "'ret'" in error["msg"], error
        assert (error["line"], error["col"]) == (4, 56) and error["origin"]["col"] == 62, error

    # Contracts and an early failure operand each create their own short-lived owner.
    source.write_text("""mut trace=0
struct Row: n uint
Row.close() uses state: trace=trace*10+n
leaf(n uint) uint!bad(Row): fail bad(Row{n})
relay(stop bool) uint!field(uint) uses state req (leaf(1) catch bad(r): r.n)==1 ens (leaf(3) catch bad(r): r.n)==3:
 if stop: fail field(leaf(2) catch bad(r): r.n)
 0
main() uses state:
 a=relay(true) catch field(v): v
 b=relay(false) catch field(v): v
 assert(a==2&&b==0&&trace==1213)
""")
    for compiler in compilers:
        check(compiler, source, "run", "-t", "interp", "--warn-leaks")
        check(compiler, source, "run", "-t", "native", "--warn-leaks")

    # Two 64-bit masks are at capacity before lowering. The call gains a
    # parameter and the caller gains a local after frame retention analysis.
    params = ",".join(f"a{i}" for i in range(64))
    args = ",".join(map(str, range(64)))
    padding = "".join(f" v{i}={i}\n" for i in range(61))
    source.write_text(f"read(p *uint) uint: *p\nleaf({params} uint) uint!bad(uint): fail bad(a63)\n"
                      f"main() uint:\n x=5\n{padding} got=leaf({args}) catch bad(v): v\n"
                      " if got+read(&x)!=68: return 1\n 0\n")
    for compiler in compilers:
        check(compiler, source, "run", "-t", "native", "--release")

    source.write_text(EXAMPLES)
    for compiler, flags in ((compilers[0], []), (compilers[1], []), (compilers[1], ["--doc"])):
        cmd = [compiler, "test", "--json", "-t", "interp", *flags, source]
        report = json.loads(subprocess.check_output(cmd, timeout=45))
        assert (report["total"], report["passed"]) == (1, 1), report
        assert report["cases"][0]["name"] == ("typed example" if flags else "typed value"), report

    source.write_text("read() uint!bad(uint): fail bad(0)\nmain() uint: read() catch bad(v): v\n")
    for compiler in compilers:
        check(compiler, source, "check", "--stack-limit", "32", error="48 bytes")
        check(compiler, source, "check", "--stack-limit", "48")

    # Repeated tags with one concrete payload type share a stack slot.
    source.write_text("""struct Row: a,b,c,d uint
read() uint!field(Row)|other(Row): fail field(Row{1,2,3,4})
main() uint: read() catch {field(r)|other(r): r.d-4}
""")
    for compiler in compilers:
        check(compiler, source, "check", "--stack-limit", "112", error="128 bytes")
        check(compiler, source, "check", "--stack-limit", "128")
        check(compiler, source, "run", "-t", "interp")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="qq-err-runtime-") as tmp:
        verify(Path(tmp) / "main.qq", (sys.argv[1], sys.argv[2]))
    print("PASS typed errors through calls, cleanup, handlers and stack checks")
