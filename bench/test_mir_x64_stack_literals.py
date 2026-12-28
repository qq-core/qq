#!/usr/bin/env python3
"""Exercise verified x86-64 tail calls that write literal argument homes."""
import argparse
from pathlib import Path
import tempfile

from direct_host import direct_runner
from test_mir_x64_stack_forward import CASES, MASK, ROOT, TARGET, check, numbers


def caller_parameters(count):
    return ",".join(f"a{j}" for j in range(count)) + " uint"


def caller_arguments(count):
    return ",".join(f"(i*{j+17})^(1<<63)" for j in range(count))


def weighted(values):
    return sum(value * (2*j+1) for j, value in enumerate(values))


def mixed():
    source = f"""mut trace uint=0
sink(v0 uint,flag bool,v2,v3,v4,v5,v6 uint,delta i8,v8 uint) i32 !empty uses state:
 trace=trace*31+v0+(if flag: 3 else: 0)+v2*5+v3*7+v4*9+v5*11+v6*13+(delta as uint)*15+v8*17
 v0&4!=0 else empty
 trace as i32
relay({caller_parameters(9)}) i32 !empty uses state: sink(a6,true,a2,a3,a4,a5,a0,-7,a8)?
main() uses io state:
 for i..{CASES}:
  v=relay({caller_arguments(9)}) !empty: (12345 as i32)
  print_u(v as uint)
  print_u(trace)
"""
    trace, expected = 0, []
    for i in range(CASES):
        a = numbers(9, i)
        trace = (trace * 31 + weighted((a[6], 1, *a[2:6], a[0], -7, a[8]))) & MASK
        signed = ((trace + (1 << 31)) & 0xffff_ffff) - (1 << 31)
        expected.extend((signed & MASK if a[6] & 4 else 12345, trace))
    return source, expected


def scalar(slots, order):
    args = ",".join(f"a{j}" if isinstance(j, int) else j[0] for j in order)
    params = ",".join(f"v{j}" for j in range(len(order))) + " uint"
    value = "+".join(f"v{j}*{2*j+1}" for j in range(len(order)))
    source = f"""mut trace uint=0
sink({params}) uint uses state:
 trace=trace*31+{value}
 trace
relay({caller_parameters(slots)}) uint uses state: sink({args})
main() uses io state:
 target=relay
 for i..{CASES}: print_u(target({caller_arguments(slots)}))
"""
    trace, expected = 0, []
    for i in range(CASES):
        a = numbers(slots, i)
        values = [a[j] if isinstance(j, int) else j[1](a) for j in order]
        trace = (trace * 31 + weighted(values)) & MASK
        expected.append(trace)
    return source, expected


def indirect_result():
    source = f"""struct Row: key,mark uint
mut trace uint=0
sink(v0,v1,v2,v3,v4,v5 uint) Row uses state:
 trace=trace*31+v0+v1*3+v2*5+v3*7+v4*9+v5*11
 Row{{key=trace mark=v0^v5}}
relay({caller_parameters(6)}) Row uses state: sink(a4,a3,a0,a2,a1,0xfedcba9876543210)
main() uses io state:
 target=relay
 for i..{CASES}:
  row=target({caller_arguments(6)})
  print_u(row.key)
  print_u(row.mark)
"""
    trace, expected = 0, []
    for i in range(CASES):
        a = numbers(6, i)
        literal = 0xfedc_ba98_7654_3210
        trace = (trace * 31 + weighted((a[4], a[3], a[0], a[2], a[1], literal))) & MASK
        expected.extend((trace, a[4] ^ literal))
    return source, expected


def cases():
    # This pair covers the sign-extended immediate and the full word
    # encodings in homes beyond the short stack displacement.
    short = ("0xffffffff80000000", lambda _: 0xffff_ffff_8000_0000)
    full = ("0xfedcba9876543210", lambda _: 0xfedc_ba98_7654_3210)
    wide = list(range(64))
    wide[0], wide[20], wide[21], wide[63] = 63, 0, 20, 21
    wide[61], wide[62] = short, full
    yield "mixed", mixed(), 1
    yield "wide", scalar(64, wide), 1
    yield "indirect-result", indirect_result(), 1
    yield "needs-slot", scalar(8, (6, 2, 1, 3, 4, 5, 7, 0, full)), 0
    yield "computed", scalar(9, (6, 2, 1, 3, 4, 5, full, 0, ("a8+1", lambda a: a[8] + 1))), 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-execution", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT, test_driver=True)
    if runner is None:
        if args.require_execution:
            parser.error("x86-64 MIR stack literals need a Linux runner")
        print("SKIP x86-64 MIR stack literals need a Linux runner")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_stack_literals_") as tmp:
        folder = Path(tmp)
        qq = args.qq.resolve()
        for name, (source, reference), selected in cases():
            for release in (False, True):
                mode = "release" if release else "checked"
                check(qq, runner, folder, f"{name}-{mode}", source, reference, selected, release)
    print("Verified x86-64 stack literals and fallback match direct x86-64 and C11")


if __name__ == "__main__":
    main()
