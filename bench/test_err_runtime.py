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

EXAMPLES = """/// ```qq test
/// read(n uint) uint!bad(uint): fail bad(n)
/// test "typed example":
///  seen=read(43) catch bad(v): v
///  assert(seen==43)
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


def verify(source, compilers):
    # The entry point is selected by function identity across modules.
    (source.parent / "other.qq").write_text("main() uint!bad(uint): fail bad(0)\n")
    source.write_text(PROGRAM)
    for compiler in compilers:
        check(compiler, source, "run", "-t", "interp")
        check(compiler, source, "run", "-t", "native")
        check(compiler, source, "run", "-t", "native", "--release")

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


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="qq-err-runtime-") as tmp:
        verify(Path(tmp) / "main.qq", (sys.argv[1], sys.argv[2]))
    print("PASS typed errors through calls, cleanup, handlers and stack checks")
