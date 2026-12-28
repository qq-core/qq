#!/usr/bin/env python3
"""Check stack argument permutations in verified x86-64 terminal calls."""
import argparse
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner, verified_artifact
from test_shared_mir import ROOT, run
from torture_output import diff_lines, run_cmd

TARGET = "x86_64-linux"
MASK = (1 << 64) - 1
CASES = 96
PERMUTATION = (6, 2, 1, 3, 4, 5, 8, 0, 7)


def numbers(count, i):
    return [i * (j + 17) ^ (1 << 63) for j in range(count)]


def scalar(slots, order, result="uint"):
    names = [f"a{j}" for j in range(slots)]
    params = ",".join(names) + " uint"
    dest = ",".join(f"v{j}" for j in range(len(order))) + " uint"
    value = "+".join(f"v{j}*{2*j+1}" for j in range(len(order)))
    args = ",".join(f"(i*{j+17})^(1<<63)" for j in range(slots))
    moved = ",".join(names[j] for j in order)
    fallible = result == "i32"
    errors = " !empty" if fallible else ""
    guard = " v0&4!=0 else empty\n" if fallible else ""
    forward = "?" if fallible else ""
    binding = "" if fallible else " target=relay\n"
    call = f"relay({args}) !empty: (12345 as i32)" if fallible else f"target({args})"
    if result == "uint":
        output = f"  print_u({call})"
    else:
        output = f"  v={call}\n  print_u(v as uint)"
    if fallible:
        output += "\n  print_u(trace)"
    source = f"""mut trace uint=0
sink({dest}) {result}{errors} uses state:
 trace=trace*31+{value}
{guard} trace{f" as {result}" if result != "uint" else ""}
relay({params}) {result}{errors} uses state: sink({moved}){forward}
main() uses io state:
{binding} for i..{CASES}:
{output}
"""
    trace, expected = 0, []
    for i in range(CASES):
        inputs = numbers(slots, i)
        trace = (trace * 31 + sum(inputs[p] * (2*j+1) for j, p in enumerate(order))) & MASK
        value = trace
        if result == "word":
            value &= 0xffff_ffff
        if fallible:
            value &= 0xffff_ffff
            if value & 0x8000_0000:
                value |= 0xffff_ffff_0000_0000
            if not (inputs[order[0]] & 4):
                value = 12345
        expected.append(value)
        if fallible:
            expected.append(trace)
    return source, expected


def aggregate():
    source = f"""struct Cell: state uint
struct Row: key,mark uint
Cell.store(a,b,c,d,e,f uint) Row:
 state=state*37+a+3*b+5*c+7*d+11*e+13*f
 Row{{key=state mark=a^f}}
relay(a,b,c,d,e,f uint,p *Cell) Row: p.store(e,d,a,f,c,b)
main() uses io state:
 target fn(uint,uint,uint,uint,uint,uint,*Cell) Row=relay
 p=Cell{{}}
 for i..{CASES}:
  row=target(i*17,i*19,i+5,i+7,i*31,i^(1<<63),&p)
  print_u(row.key)
  print_u(row.mark)
"""
    state, expected = 0, []
    for i in range(CASES):
        a, b, c, d, e, f = i*17, i*19, i+5, i+7, i*31, i ^ (1 << 63)
        state = (state * 37 + e + 3*d + 5*a + 7*f + 11*c + 13*b) & MASK
        expected.extend((state, e ^ b))
    return source, expected


def check(qq, runner, folder, name, source, values, selected, release=True):
    folder = folder.resolve()
    src = folder / f"{name}.qq"
    src.write_text(source, encoding="utf-8")
    profile = ("--release",) if release else ()
    build = ("build", *profile, "-t", TARGET, "--verify-output")
    mir, direct, native = (folder / f"{name}-{route}" for route in ("mir", "direct", "native"))
    receipt = mir.with_suffix(".json")
    rc, out, err, expired = run_cmd([qq, *build, "--mir", "--timings", "--receipt", receipt,
                                    "-o", mir, src], 90, ROOT)
    picked = re.findall(r"^mir: (\d+) functions?$", err, re.M)
    if rc or expired or out or picked != [str(selected)]:
        raise ValueError(f"{src.name} expected {selected} MIR bodies, exit={rc} timeout={expired}\n{out}{err}")
    verified_artifact(receipt.read_bytes(), mir, TARGET, release)
    receipt = direct.with_suffix(".json")
    run(qq, *build, "--receipt", receipt, "-o", direct, src)
    verified_artifact(receipt.read_bytes(), direct, TARGET, release)
    run(qq, "build", *profile, "-t", "native", "-o", native, src)
    if not selected and mir.read_bytes() != direct.read_bytes():
        raise ValueError(f"{src.name} fallback changed the direct image")
    if selected and mir.stat().st_size > direct.stat().st_size:
        raise ValueError(f"{src.name} expanded the verified image")
    reference = "".join(f"{value}\n" for value in values)
    for route, cmd in (("mir", (*runner, mir)), ("direct", (*runner, direct)), ("c11", (native,))):
        actual = run(*cmd)
        if actual != reference:
            raise ValueError("\n".join(diff_lines(src.name, reference, route, actual)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-execution", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_execution:
            parser.error("x86-64 MIR stack forwarding needs a Linux runner")
        print("SKIP x86-64 MIR stack forwarding needs a Linux runner")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_stack_forward_") as tmp:
        folder = Path(tmp)
        qq = args.qq.resolve()
        check(qq, runner, folder, "cycle", *scalar(9, PERMUTATION), 1)
        # Cross the disp8 boundary and use the last permitted incoming word.
        wide = list(range(64))
        wide[0], wide[20], wide[21], wide[63] = 63, 0, 20, 21
        check(qq, runner, folder, "wide-cycle", *scalar(64, wide), 1)
        check(qq, runner, folder, "sret", *aggregate(), 1)
        check(qq, runner, folder, "needs-slot", *scalar(8, (6, 2, 1, 3, 4, 5, 7, 0, 7)), 0)
        for result in ("int", "word", "i32"):
            for release in (False, True):
                mode = "release" if release else "checked"
                check(qq, runner, folder, f"{result}-{mode}", *scalar(9, PERMUTATION, result), 1, release)
    print("MIR, direct and C11 agree for stack permutations, return types and wider callees")


if __name__ == "__main__":
    main()
