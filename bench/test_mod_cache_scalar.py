#!/usr/bin/env python3
"""Compare native builds after edits to literals and binary operators."""
import argparse
from pathlib import Path
import platform
import tempfile

from test_mod_cache_build import Build, change
from test_mod_cache_bundle import ROOT, require


ENTRY = "import core\nmain() uint:\n a uint[4]=[7,11,13,17]\n a[core.offset() - 1]\n"
SCALAR = """offset() uint:
 n=1
 if (n&1)!=0:
  n += 2
 else:
  n ^= 3
 n
"""
BOUNDS = b"qq trap 0x05 (bounds) at main.qq:4"


def build(trial, code, trap=None):
    cached = trial.compare(exit_code=code, trap=trap)
    require(trial.build(False, "--verify-output") == cached, "verified build differs from cache replay")


def string_result(trial):
    source = """KEY=2
ALT=2
NEXT=3
pick(k uint) str:
 match k:
  0|KEY: "old"
  NEXT: "xyz"
  _: "abc"
"""
    change(trial.main, 'import core\nmain() uint: core.pick(2)[1] as uint\n')
    change(trial.core, source)
    build(trial, 108)
    seed = trial.records(pin=True)
    change(trial.core, source.replace("old", "new"))
    build(trial, 101)
    require(len(seed) == 3 and trial.records() == seed, "an equal length string result replaced the checked graph")
    short = source.replace("old", "x")
    change(trial.core, short)
    build(trial, 1, b"qq trap 0x05 (bounds) at main.qq:2")
    require(trial.records() == seed, "a shorter string result replaced the checked graph")
    change(trial.core, short.replace("0|KEY", "0|ALT"))
    build(trial, 1, b"qq trap 0x05 (bounds) at main.qq:2")
    require(trial.records() != seed, "a renamed pattern kept the checked graph")


def signed_chain(trial):
    change(trial.main, """import core
read(n uint) uint!bad(uint): fail bad(n)
main() uint: read(core.pick(8)) catch bad(n): n
""")
    # A changed first comparison can start evaluating the signed division.
    fallback(trial, "pick(n int) uint: if 3<2<n/2: 7 else: 65\n", "3<", "1<", 65, 7)


def integer_condition(trial, condition, before, after, prefix=""):
    change(trial.main, """import core
read(n uint) uint!bad(uint): fail bad(n)
main() uint:
 i=read(core.pick()) catch bad(n): n
 v uint[2]=[97,71]
 v[i]
""")
    source = f"pick(n uint=1) uint:{prefix} if {condition}: 0 else: 2\n"
    bounds = b"qq trap 0x05 (bounds) at main.qq:6"
    change(trial.core, source)
    build(trial, 97)
    seed = trial.records(pin=True)
    change(trial.core, source.replace(before, after))
    build(trial, 1, bounds)
    require(len(seed) == 3 and trial.records() == seed, "integer condition replaced the checked graph")
    change(trial.core, source)
    build(trial, 97)
    require(trial.records() == seed, "restoring the condition replaced the checked graph")
    change(trial.core, source.replace("=1", "=2"))
    build(trial, 1, bounds)
    require(trial.records() != seed, "a changed default kept the checked graph")


def integer_result(trial):
    source = """KEY=2
ALT=2
NEXT=3
pick(k uint) uint:
 match k:
  0|KEY: 1
  NEXT: 4
  _: 0
"""
    change(trial.main, 'import core\nmain() uint: "ab"[core.pick(2)] as uint\n')
    change(trial.core, source)
    build(trial, 98)
    seed = trial.records(pin=True)
    changed = source.replace("KEY: 1", "KEY: 0x2")
    change(trial.core, changed)
    build(trial, 1, b"qq trap 0x05 (bounds) at main.qq:2")
    require(len(seed) == 3 and trial.records() == seed, "a changed integer result replaced the checked graph")
    change(trial.core, changed.replace("0|KEY", "0|ALT"))
    build(trial, 1, b"qq trap 0x05 (bounds) at main.qq:2")
    require(trial.records() != seed, "a renamed pattern kept the checked graph")


def match_result(trial):
    source = r"""offset(s str) ?byte:
 c=s[0]
 match c:
  'a': '\x01'
  _: none
"""
    entry = 'import core\nmain() uint:\n n=core.offset("a") else return 0\n "ab"[n as uint] as uint\n'
    change(trial.main, entry)
    initial = r"'\x01'"
    for before, bad, safe in ((initial, r"'\x02'", r"'\0'"), ("1", "2", "0x00")):
        change(trial.core, source.replace(initial, before))
        build(trial, 98)
        seed = trial.records(pin=True)
        require(len(seed) == 3, "missing checked records")
        for after, code, trap in ((bad, 1, BOUNDS), (safe, 97, None)):
            change(trial.core, source.replace(initial, after))
            build(trial, code, trap)
            require(trial.records() == seed, "a changed byte result replaced the checked graph")
        change(trial.core, source.replace(initial, bad).replace("'a'", "'b'"))
        build(trial, 0)
        require(trial.records() != seed, "a changed pattern kept the checked graph")


def earlier_reflection(trial):
    helper = """struct Fields: x,y byte
pick(s str, i uint) uint: s[i] as uint
sum(s str) uint:
 n=0
 for i,f in Fields.fields: n+=pick(s,i)
 n
"""
    match = r"""offset(c byte) ?byte:
 match c:
  'a': '\x01'
  _: none
"""
    suffix = "read(s str) uint: pick(s,0)\n"
    entry = 'import core\nmain() uint:\n n=core.offset(\'a\') else return 0\n'
    entry += ' core.sum("ab")+n as uint+core.read("\\0")\n'
    change(trial.main, entry)
    for source, earlier in ((helper + match, True), (match + helper, False)):
        source += suffix
        change(trial.core, source)
        build(trial, 196)
        seed = trial.records(pin=True)
        require(len(seed) == 3, "missing checked records")
        change(trial.core, source.replace(r"'\x01'", r"'\t'"))
        build(trial, 204)
        require((trial.records() == seed) == earlier, "expected only the earlier field loop to keep its locations")


def unused_scalar(trial, method, errors):
    name = "Right.adjust" if method else "adjust"
    call = "core.Right{}.adjust(v)" if method else "core.adjust(v)"
    source = f"""struct Left: n uint
struct Right: n uint
Left.adjust(x uint) uint: x
{name}(x uint) uint: x+4
"""
    entry = "import core\n"
    if errors:
        entry += "read(n uint) uint!bad(uint): fail bad(n)\n"
    entry += "main() uint:\n v=7\n" + " v=v^3\n" * 512 + " core.Left{}.adjust(v)\n"
    change(trial.main, entry)
    change(trial.core, source)
    build(trial, 7)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    change(trial.core, source.replace("x+4", "x+5"))
    build(trial, 7)
    require(trial.records() == seed, "unused function replaced the checked graph")
    image, = trial.cache.rglob("*.x64edit")
    previous = image.read_bytes()
    change(trial.core, source.replace("x+4", "x+13"))
    build(trial, 7)
    require(trial.records() == seed, "wider integer result replaced the checked graph")
    require(image.stat().st_size == 96, "wider unused function duplicated the original image")
    require(image.read_bytes() != previous, "wider integer kept the previous image reference")
    change(trial.main, entry.replace("core.Left{}.adjust(v)", call))
    build(trial, 20)
    change(trial.core, source)
    build(trial, 11)


def operator_bounds(trial):
    source = "offset() uint:\n n=3\n n-2\n"
    change(trial.main, ENTRY)
    change(trial.core, source)
    build(trial, 7)
    original = trial.records(pin=True)
    require(len(original) == 3, "missing checked records")
    for expr in ("n+2", "n<<2"):
        change(trial.core, source.replace("n-2", expr))
        build(trial, 1, BOUNDS)
        require(trial.records() == original, f"changing n-2 to {expr} replaced the checked graph")


def elif_bounds(trial):
    change(trial.main, ENTRY.replace("offset()", "offset(5)"))
    source = "offset(n uint) uint: if n<2: 1 elif n<5: 2 elif n<6: 3 else: 5\n"
    change(trial.core, source)
    build(trial, 13)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for old, new, code, trap in (("n<6", "n<3", 1, BOUNDS), ("n<5", "n<7", 11, None), (": 3", ": 1", 7, None),
                                 ("n<6", "n<03", 1, BOUNDS), ("n<2", "n<12", 7, None),
                                 ("n<5", "n<0x07", 11, None), ("n<6", "n<0_5", 1, BOUNDS),
                                 ("n<5", "n<=5", 11, None), ("n<6", "n==6", 1, BOUNDS)):
        change(trial.core, source.replace(old, new))
        build(trial, code, trap)
        require(trial.records() == seed, f"changing {old} to {new} replaced the checked graph")


def scalar(trial):
    change(trial.main, ENTRY)
    change(trial.core, SCALAR)
    build(trial, 13)
    original = trial.records(pin=True)
    require(len(original) == 3, "missing checked records")
    for old, new, code, trap in (("n&1", "n^1", 11, None), ("!=0", "==0", 11, None),
                                 ("+= 2", "+= 9", 1, BOUNDS)):
        change(trial.core, SCALAR.replace(old, new))
        build(trial, code, trap)
        require(trial.records() == original, f"changing {old} to {new} replaced the checked graph")
    build(trial, 1, BOUNDS)
    require(trial.records() == original, "the repeated scalar edit republished checked records")
    change(trial.core, SCALAR.replace("n=1", "n=3").replace("+= 2", "+= 1"))
    build(trial, 17)
    require(trial.records() == original, "two changed parser sites did not match their checked sites")
    change(trial.core, SCALAR)
    build(trial, 13)
    require(trial.records() == original, "reverting the edit lost the original checked generation")


def width(trial):
    change(trial.main, ENTRY)
    source = "const START=1\n" + SCALAR.replace("n=1", "n=START")
    change(trial.core, source)
    build(trial, 13)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    # The edited token shifts all following byte offsets. Recompute the
    # caller's bounds decision even though its own module is untouched.
    for digits, code, trap in (("12", 1, BOUNDS), ("123", 1, BOUNDS), ("03", 17, None), ("2", 13, None)):
        change(trial.core, source.replace("+= 2", "+= " + digits))
        build(trial, code, trap)
        require(trial.records() == seed, "a scalar width edit replaced the checked graph")


def shifted_operand(trial):
    change(trial.main, ENTRY.replace("core.offset()", "core.offset()+core.flag()+core.flag()"))
    # Changing 11 shifts the right operand and the end of the later zero() call.
    # The two omitted arguments still refer to the same default in core.
    source = "offset() uint: 11-8\nflag(neg bool=false) uint: if neg: 1 else: zero()\nzero() uint: 0\n"
    change(trial.core, source)
    build(trial, 13)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for digits, code, trap in (("9", 7, None), ("111", 1, BOUNDS), ("0b1_100", 17, None), ("11", 13, None)):
        change(trial.core, source.replace("11", digits))
        build(trial, code, trap)
        require(trial.records() == seed, "an unchanged copied default replaced the checked graph")
    change(trial.core, source.replace("false", "true"))
    build(trial, 1, BOUNDS)
    require(trial.records() != seed, "a changed copied default kept the checked graph")


def spelling(trial, old, new):
    # Equal values move later columns even when no typed operand changes.
    change(trial.main, ENTRY)
    source = "offset() uint:\n a,b=(1+" + old + ",1)\n a+b\n"
    change(trial.core, source)
    build(trial, 13)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    change(trial.core, source.replace("+" + old + ",", "+" + new + ","))
    build(trial, 13)
    require(trial.records() == seed, f"changing {old} to {new} replaced the checked graph")
    change(trial.core, source)
    build(trial, 13)
    require(trial.records() == seed, "reverting the spelling lost the original checked generation")


def bit_count(trial, body, before, after):
    change(trial.main, ENTRY)
    source = "offset() uint:\n " + body + "\n"
    change(trial.core, source)
    build(trial, 7)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    change(trial.core, source.replace(before, after))
    build(trial, 1, BOUNDS)
    require(trial.records() == seed, f"changing {before} to {after} replaced the checked graph")
    change(trial.core, source)
    build(trial, 7)
    require(trial.records() == seed, "reverting a bit count replaced the checked graph")


def adjacent_call(trial):
    change(trial.main, ENTRY)
    source = "offset() uint: adjust(1)+1\nadjust(n uint) uint: n+1\n"
    change(trial.core, source)
    build(trial, 13)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for number, code, trap in (("10", 1, BOUNDS), ("2", 17, None), ("1", 13, None)):
        change(trial.core, source.replace(")+1", ")+" + number))
        build(trial, code, trap)
        require(trial.records() == seed, "an unchanged call discarded the checked graph")


def comment_offsets(trial):
    # Compare sites after a longer doc line, an unchanged call and a shorter suffix.
    change(trial.main, ENTRY)
    source = ("/// Original\r\noffset() uint:\r\n n=adjust(1) // value\r\n n +  2 // sum\r\n"
              "adjust(n uint) uint: n\r\n")
    change(trial.core, source)
    build(trial, 13)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for edit, code, trap in (
        (source.replace("Original", "Offset in bytes").replace("value", "n").replace("n +  2", "n +  4"), 1, BOUNDS),
        (source.replace("Original", "Byte offsets").replace("value", "n").replace("n +  2", "n +  1"), 11, None),
        (source.replace("n +  2 // sum", "n -  2 // difference"), 1, BOUNDS),
    ):
        change(trial.core, edit)
        build(trial, code, trap)
        require(trial.records() == seed, "moving byte offsets discarded a checked scalar edit")
    change(trial.core, source.replace("Original", "Offset in bytes").replace("n +  2", "n  - 2"))
    build(trial, 1, BOUNDS)
    require(trial.records() != seed, "a moved operator reused the original source layout")


def divisor(trial, body):
    # The return is constant even when a local divisor reaches zero.
    source = "offset() uint:\n n=1\n" + body + "\n x&0\n"
    change(trial.main, "import core\nmain() uint: core.offset()\n")
    change(trial.core, source)
    build(trial, 0)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    change(trial.core, source.replace("n=1", "n=3"))
    build(trial, 1, b"(div0) at core.qq:" + str(source.count("\n") - 1).encode())
    require(trial.records() == seed, "a divisor edit replaced the checked graph")
    change(trial.core, source)
    build(trial, 0)


def mixed(trial):
    source = 'offset() uint:\n n=3\n n ^= 1\n n\nlabel() bool: "on"=="on"\n'
    change(trial.main, "import core\nmain() uint: core.offset()+(if core.label(): 7 else: 0)\n")
    change(trial.core, source)
    build(trial, 9)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    change(trial.core, source.replace("^= 1", "^= 2").replace('"on"==', '"no"=='))
    build(trial, 1)
    require(trial.records() == seed, "one module can contain two independently admitted edits")


def narrow(trial):
    source = "offset() i8: -128\n"
    change(trial.main, "import core\nmain() int: 0-(core.offset() as int)\n")
    change(trial.core, source)
    build(trial, 128)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    change(trial.core, source.replace("128", "127"))
    build(trial, 127)
    require(trial.records() == seed, "a signed scalar edit did not reuse checked records")
    change(trial.core, source.replace("128", "7"))
    build(trial, 7)
    require(trial.records() == seed, "a shorter signed literal replaced the checked graph")
    for digits in ("129", "1290"):
        change(trial.core, source.replace("128", digits))
        diagnostics, _, _ = trial.compare(status=1)
        require(b"E116" in diagnostics[2], diagnostics)
        require(trial.records() == seed, "a rejected literal replaced the checked generation")


def chain(trial):
    source = "offset(n uint) uint: if 1<=n+1<=5: 1 else: 5\n"
    change(trial.main, ENTRY.replace("offset()", "offset(4)"))
    change(trial.core, source)
    build(trial, 7)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for old, new in (("<=5", "<=4"), ("+1", "+2")):
        change(trial.core, source.replace(old, new))
        build(trial, 1, BOUNDS)
        require(trial.records() == seed, "a changed comparison operand replaced the checked graph")
    change(trial.core, source.replace("<=5", "<5"))
    build(trial, 1, BOUNDS)
    require(trial.records() != seed, "a changed comparison operator kept the checked graph")


def character(trial):
    source = "offset(c byte) uint: if c=='a': 2 else: 9\n"
    change(trial.main, ENTRY.replace("offset()", "offset('a')"))
    change(trial.core, source)
    build(trial, 11)
    seed = trial.records(pin=True)
    require(len(seed) == 3, "missing checked records")
    for value in ("'z'", r"'\n'", r"'\xff'"):
        change(trial.core, source.replace("'a'", value))
        build(trial, 1, BOUNDS)
        require(trial.records() == seed, f"changing a character to {value} replaced the checked graph")
    change(trial.core, source.replace("'a'", r"'\xzz'"))
    diagnostics, _, _ = trial.compare(status=1)
    require(b"E007" in diagnostics[2] and trial.records() == seed, diagnostics)
    change(trial.core, source)
    build(trial, 11)


def fallback(trial, source, before, after, old, new, trap=None):
    change(trial.core, source)
    build(trial, old)
    original = trial.records(pin=True)
    require(len(original) == 3, "missing checked records")
    change(trial.core, source.replace(before, after))
    build(trial, new, trap)
    require(trial.records() != original, "an unsupported edit reused the checked generation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP direct build cache test requires x86-64 Linux")
        return
    cases = (
        ("operator bounds", operator_bounds, ()),
        ("elif bounds", elif_bounds, ()),
        ("scalar", scalar, ()),
        ("unused method", unused_scalar, (True, True)),
        ("unused method without errors", unused_scalar, (True, False)),
        ("unused function", unused_scalar, (False, False)),
        ("decimal width", width, ()),
        ("integer result", integer_result, ()),
        ("string result", string_result, ()),
        ("separator", spelling, ("1", "0_1")),
        ("radix", spelling, ("0x1", "1")),
        ("array type", fallback, ("offset() uint:\n a byte[1+2]\n a.len\n", "1+2", "0x1+2", 3, 3)),
        ("adjacent call", adjacent_call, ()),
        ("bit count", bit_count, ("n=1\n 64-clz(n)", "n=1", "n=0")),
        ("bit mask", bit_count, ("n=0\n 64-clz(n|1)", "n|1", "n|0")),
        ("bit argument", fallback, ("offset() uint: popcnt(1)\n", "(1)", "(3)", 1, 2)),
        ("comment offsets", comment_offsets, ()),
        ("division", divisor, (" x=21/(3-n)",)),
        ("remainder assignment", divisor, (" x=21\n x%=3-n",)),
        ("mixed literals", mixed, ()),
        ("chained comparison", chain, ()),
        ("character", character, ()),
        ("byte match", match_result, ()),
        ("chained integer", integer_condition, ("0<=n<2", "<2", "<1")),
        ("integer membership", integer_condition, ("1 in (n,4)", "if 1", "if 2")),
        ("narrow membership", integer_condition, ("((n+255) as byte in ('X',0))==true", "255", "256")),
        ("signed chain", signed_chain, ()),
        ("unsigned divisor", integer_condition, ("(n as byte)/2==0", "/2", "/1")),
        ("local reassignment", integer_condition, ("x==0", "^1", "^2", "\n x=n\n x=x^1\n")),
        ("early return", integer_condition, ("n==3", "<2", "<1", "\n if n<2: return 0\n")),
        ("earlier reflection", earlier_reflection, ()),
        ("literal kind", fallback, ("offset() byte: 'd'\n", "'d'", "100", 100, 100)),
        ("signed narrow", narrow, ()),
        ("shifted operand", shifted_operand, ()),
        ("precedence", fallback, ("offset() uint: 2+1+1\n", "2+1+1", "2<<1+1", 4, 8)),
        ("two widths", fallback, ("offset() uint: 2+1\n", "2+1", "12+10", 3, 22)),
        ("call", fallback, ("offset() uint: adjust(2)\nadjust(n uint) uint: n+1\n", "(2)", "(4)", 3, 5)),
        ("call text", fallback, ('offset() uint: pick("a")+1\npick(s str) uint: s.len\n', '"a")+1', '"b")+2', 2, 3)),
        ("checked index", fallback, ("offset() uint:\n a uint[2]=[5,9]\n a[1]\n", "[1]", "[3]", 9, 1,
                                      b"qq trap 0x05 (bounds) at core.qq:3")),
        ("constant name", fallback, ("A=2\nB=2\noffset() uint: A+1\n", "A+", "B+", 3, 3)),
        ("wider constant", fallback, ("const OFFSET=3\noffset() uint: OFFSET\n", "=3", "=13", 3, 13)),
        ("constant", fallback, ("const OFFSET=3\noffset() uint: OFFSET\n", "=3", "=5", 3, 5)),
    )
    for label, case, values in cases:
        with tempfile.TemporaryDirectory(prefix="qq_scalar_edit_") as directory:
            trial = Build(Path(directory).resolve(), args.qq.resolve())
            case(trial, *values)
            print(f"PASS {label}", flush=True)


if __name__ == "__main__":
    main()
