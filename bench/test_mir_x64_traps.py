#!/usr/bin/env python3
"""Exercise checked x86-64 MIR with compact and stripped trap diagnostics."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"

CALLER_CALLEE = """import leaf: read
root(s str,i,j uint) uint:
 if i==0: return s[i] as uint
 read(s,j)
main() int uses io:
 f fn(str,uint,uint) uint=root
 print_u(f(arg(1),arg(2).len,arg(3).len))
 0
"""

# Both checks occur on line 3. Their source files distinguish them.
CALLEE = """

pkg read(s str,j uint) uint: s[j] as uint
"""

# The two reads of s[j] share a value, but the direct branches have different lines.
COLLISION = """struct Pair: x,y uint
read(p Pair,s str,i,j uint) uint:
 x=((s[i] as uint)*p.x+
  (s[j] as uint))+((s[j] as uint)*p.y)
 x
main() int uses io:
 f fn(Pair,str,uint,uint) uint=read
 print_u(f(Pair{211,73},arg(1),arg(2).len,arg(3).len))
 0
"""

# Either operation may fail first. A shared div0 diagnostic loses the second line.
DIVISION = """divide(a,b uint) uint:
 q=120/a
 r=35%b
 q+r
main() int uses io:
 f fn(uint,uint) uint=divide
 print_u(f(arg(1).len,arg(2).len))
 0
"""

# Compound operators use statement locations. The last check uses an expression.
COMPOUND = """compound(a,b,c uint) uint:
 x=120
 x/=a
 x%=b
 x+(35%c)
main() int uses io:
 f fn(uint,uint,uint) uint=compound
 print_u(f(arg(1).len,arg(2).len,arg(3).len))
 0
"""

# The deeper call still reaches item through a direct call. The other copy inlines.
MIXED = """item(s str,i,j uint) uint:
 z=j
 j*3+(
  s[i+z] as uint)
offset(s str,i,j uint) uint: item(s,i+1,j)
deep(s str,i,j uint) uint: offset(s,i,j)
read(s str,i,j uint) uint:
 deep(s,i,j)+offset(s,i,j)
main() int uses io:
 f fn(str,uint,uint) uint=read
 print_u(f(arg(1),arg(2).len,arg(3).len))
 0
"""

# The explicit guard makes both copies safe and lets MIR remove the remaining call.
PROVED = """item(s str,i,j uint) uint:
 z=j
 z*3+(
  s[i] as uint)
offset(s str,i,j uint) uint: item(s,i,j)
deep(s str,i,j uint) uint: offset(s,i,j)
read(s str,i,j uint) uint:
 x=i+1+j
 if x>=s.len: return 0
 deep(s,x,j)+offset(s,x,j)
main() int uses io:
 f fn(str,uint,uint) uint=read
 print_u(f(arg(1),arg(2).len,arg(3).len))
 0
"""


# Three direct checks share one location. MIR can merge the repeated index,
# leaving room to reintroduce a proved check inside the loop under a count limit.
PROVED_LOOP = """read(s str,n,j,limit uint) uint:
 if n==0||n>s.len: return 0
 sum=(s[j] as uint)+(s[j^1] as uint)+(s[j] as uint)
 k=0
 while true:
  if k>=limit: break
  sum+=s[n-1] as uint
  k++
 sum
main() int uses io:
 f fn(str,uint,uint,uint) uint=read
 print_u(f(arg(1),arg(2).len,arg(3).len,arg(4).len))
 0
"""


# Direct x86-64 still checks division even when the source verifier proves it.
DIVISION_PROOF = """read(s str,d uint) uint:
 if d<4: return 0
 (s[0] as uint)+120/(d-3)
main() int uses io:
 f fn(str,uint) uint=read
 print_u(f(arg(1),arg(2).len))
 0
"""


# Initialization stores method addresses in both vtables while MIR changes the linked layout.
VTABLE = """import std/io.*

iface Route:
 transform(x uint) uint
 tag() uint

struct Offset: n uint
struct Scale: n uint
Offset.transform(x uint) uint: x+n
Offset.tag() uint: 37
Scale.transform(x uint) uint: x*n
Scale.tag() uint: 193

apply(m Route,x uint) uint: m.transform(x)^m.tag()
choose(s str,i,seed uint) uint:
 x=s[i] as uint
 if seed<129: return (x^seed)*3
 (x+seed)*5

main() int uses io alloc:
 a=Offset{39};b=Scale{11}
 dynamic fn(Route,uint) uint=apply
 run fn(str,uint,uint) uint=choose
 s="qq native bridge"
 if arg(1)=="oob": return run(s,s.len,0) as int
 for i..256:
  v=if i&1==0: dynamic(&a as Route,i) else: dynamic(&b as Route,i)
  w=run(s,i%s.len,i)
  println(f"{i} {v} {w}")
 0
"""


# Either check can fail first depending on the selected function.
ORDER = """bounds_first(s str,i,d uint) uint:
 x=s[i] as uint
 y=120/d
 x+y
division_first(s str,i,d uint) uint:
 x=120/d
 y=s[i] as uint
 x+y
main() int uses io:
 f fn(str,uint,uint) uint=if arg(4).len==0: bounds_first else: division_first
 print_u(f(arg(1),arg(2).len,arg(3).len))
 0
"""


# The branch arms establish different lower bounds for the selected view.
GUARDED_PREFIX = """read(s, t str, flip bool, i, j, d uint) uint:
 if flip:
  if s.len < 2: return 0
 else:
  if t.len < 3: return 0
  s = t
 a = s[1] as uint
 x = s[i] as uint
 y = 120 / d
 z = s[j] as uint
 a + x + y + z

main() int uses io:
 f fn(str, str, bool, uint, uint, uint) uint = read
 print_u(f(arg(1), arg(2), arg(3).len != 0, arg(4).len, arg(5).len, arg(6).len))
 0
"""


def expect(actual, expected, context):
    if actual != expected:
        raise ValueError(f"{context} expected {expected!r}, got {actual!r}")


def build(qq, src, name, flags):
    out = src.with_name(name)
    receipt = out.with_suffix(".json")
    cmd = [qq, "build", "-t", TARGET, "--release", "--verify-output", "--timings",
           "--receipt", receipt, "-o", out, src, *flags]
    built = subprocess.run(cmd, capture_output=True, timeout=45)
    if built.returncode != 0:
        raise ValueError(f"{src.parent.name} {name} build exited {built.returncode}\n{built.stderr!r}")
    verified_artifact(receipt.read_bytes(), out, TARGET, release=True)
    selected = re.search(rb"(?m)^mir: (\d+) functions?", built.stderr)
    return out, int(selected[1]) if selected else 0


def check(qq, base, name, source, runner, cases, trap=("05", "bounds"), imports=()):
    folder = base / name
    folder.mkdir()
    src = folder / "main.qq"
    src.write_text(source)
    for filename, text in imports:
        (folder / filename).write_text(text)
    counts = []
    for mode, flags in (
        ("direct", ()),
        ("mir", ("--mir",)),
        ("stripped", ("--mir", "--strip-traps")),
    ):
        exe, count = build(qq, src, mode, flags)
        counts.append(count)
        if runner is None:
            continue
        for argv, result in cases:
            p = subprocess.run([*runner, exe, *argv], capture_output=True, timeout=15)
            if isinstance(result, int):
                expected = (0, f"{result}\n".encode(), b"")
            elif isinstance(result, bytes):
                expected = (0, result, b"")
            else:
                code, reason, location = (*trap, result) if isinstance(result, str) else result
                where = "" if mode == "stripped" else f" ({reason}) at {location}"
                expected = (1, b"", f"qq trap 0x{code}{where}\n".encode())
            expect((p.returncode, p.stdout, p.stderr), expected, f"{name} {mode} {argv!r}")
    return counts


def check_vtable(qq, base, runner):
    text = b"qq native bridge"
    reference = []
    for i in range(256):
        value = ((i * 11) ^ 193) if i & 1 else ((i + 39) ^ 37)
        byte = text[i % len(text)]
        scalar = (byte ^ i) * 3 if i < 129 else (byte + i) * 5
        reference.append(f"{i} {value} {scalar}\n")
    counts = check(qq, base, "vtable", VTABLE, runner, [
        ((), "".join(reference).encode()),
        (("oob",), "main.qq:16"),
    ])
    expect(counts[0], 0, "vtable direct selection count")
    if min(counts[1:]) == 0:
        raise ValueError(f"vtable MIR selection missing in {counts}")
    folder = base / "vtable"
    if (folder / "direct").read_bytes() == (folder / "mir").read_bytes():
        raise ValueError("vtable MIR build did not change the direct image")
    for mode in ("direct", "mir", "stripped"):
        receipt = json.loads((folder / f"{mode}.json").read_text())
        if receipt["verified_indirect_calls"] < 2:
            raise ValueError(f"vtable {mode} did not verify both indirect calls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    qq = parser.parse_args().qq.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    runner = direct_runner(TARGET, ROOT)
    with tempfile.TemporaryDirectory(prefix="qq_mir_x64_traps_") as tmp:
        base = Path(tmp).resolve()
        check_vtable(qq, base, runner)
        collision = check(qq, base, "collision", COLLISION, runner, [
            (("x", "", "b"), "main.qq:3"),
            (("ab", "", "b"), 97 * 211 + 98 * 74),
        ])
        expect(collision, [0, 1, 1], "collision selection counts")
        caller_callee = check(qq, base, "caller-callee", CALLER_CALLEE, runner, [
            (("abc", "a", "a"), 98),
            (("", "", ""), "main.qq:3"),
            (("", "a", ""), "leaf.qq:3"),
        ], imports=(("leaf.qq", CALLEE),))
        expect(caller_callee, [0, 2, 2], "caller-callee selection counts")
        division = check(qq, base, "division", DIVISION, runner, [
            (("abcd", "xyz"), 32),
            (("", "xyz"), "main.qq:2"),
            (("abcd", ""), "main.qq:3"),
            (("", ""), "main.qq:2"),
        ], trap=("10", "div0"))
        expect(division, [0, 1, 1], "division selection counts")
        compound = check(qq, base, "compound", COMPOUND, runner, [
            (("abcd", "abcde", "xyz"), 2),
            (("", "abcde", "xyz"), "main.qq:3"),
            (("abcd", "", "xyz"), "main.qq:4"),
            (("abcd", "abcde", ""), "main.qq:5"),
            (("", "", ""), "main.qq:3"),
        ], trap=("10", "div0"))
        expect(compound, [0, 1, 1], "compound selection counts")
        mixed = check(qq, base, "mixed", MIXED, runner, [(("", "", ""), "main.qq:3"), (("ab", "", ""), 2 * 98)])
        if mixed[1] == 0 or mixed[2] != mixed[1] + 1:
            raise ValueError(f"mixed selection counts differ from the expected relationship: {mixed}")
        # Keep the statement and the index on the same line in both direct layouts.
        control = MIXED.replace("j*3+(\n  s[i+z] as uint)", "j*3+(s[i+z] as uint)")
        control = control.replace("read(s str,i,j uint)", "read(s str,i,j,k uint)")
        control = control.replace("deep(s,i,j)+offset(s,i,j)", "deep(s,i,j)+offset(s,k,j)")
        control = control.replace("fn(str,uint,uint)", "fn(str,uint,uint,uint)")
        control = control.replace("arg(3).len))", "arg(3).len,arg(4).len))")
        check(qq, base, "different-index", control, runner, [
            (("", "", "", ""), "main.qq:3"),
            (("ab", "", "", "c"), "main.qq:3"),
            (("abc", "", "", "c"), 197),
        ])
        proved = check(qq, base, "proved", PROVED, runner, [(("", "", ""), 0), (("abc", "", "c"), 2 * (3 + 99))])
        expect(proved, [0, 1, 1], "proved selection counts")
        elided = check(qq, base, "elided-loop", PROVED_LOOP, runner, [
            (("abcd", "12", "x", "xyz"), 587),
            (("a", "1", "", ""), "main.qq:3"),
            (("a", "12", "", ""), 0),
        ])
        expect(elided, [0, 0, 0], "elided-loop selection counts")
        loop = base / "elided-loop"
        direct_stripped, selected = build(qq, loop / "main.qq", "direct-stripped", ("--strip-traps",))
        expect(selected, 0, "elided-loop direct stripped selection count")
        if (loop / "direct").read_bytes() != (loop / "mir").read_bytes():
            raise ValueError("elided-loop MIR fallback changed the direct image")
        if direct_stripped.read_bytes() != (loop / "stripped").read_bytes():
            raise ValueError("elided-loop MIR fallback changed the stripped direct image")
        division_proof = check(qq, base, "division-proof", DIVISION_PROOF, runner, [
            (("a", "dddd"), 217),
            (("", "ddd"), 0),
            (("", "dddd"), "main.qq:3"),
        ])
        expect(division_proof, [0, 1, 1], "division-proof selection counts")
        order = check(qq, base, "order", ORDER, runner, [
            (("", "", "", ""), ("05", "bounds", "main.qq:2")),
            (("", "", "", "r"), ("10", "div0", "main.qq:6")),
            (("abc", "a", "", ""), ("10", "div0", "main.qq:3")),
            (("", "", "x", "r"), ("05", "bounds", "main.qq:7")),
            (("abc", "a", "xyz", ""), 138),
            (("abc", "a", "xyz", "r"), 138),
        ])
        expect(order, [0, 2, 2], "order selection counts")
        prefix = check(qq, base, "prefix", GUARDED_PREFIX, runner, [
            (("a", "XYZ", "t", "xxxx", "xxxx", ""), 0),
            (("abcd", "XY", "", "xxxx", "xxxx", ""), 0),
            (("ab", "XYZ", "t", "i", "", "ddd"), 333),
            (("ab", "XYZ", "", "i", "jj", "dd"), 328),
            (("ab", "XYZ", "", "iii", "jjj", ""), "main.qq:8"),
            (("ab", "XYZ", "", "i", "jjj", ""), ("10", "div0", "main.qq:9")),
            (("ab", "XYZ", "", "i", "jjj", "dd"), "main.qq:10"),
        ])
        expect(prefix, [0, 1, 1], "prefix selection counts")
    tested = "diagnostics and selections" if runner is not None else "verified selections"
    print(f"PASS x86-64 MIR trap {tested}")


if __name__ == "__main__":
    main()
