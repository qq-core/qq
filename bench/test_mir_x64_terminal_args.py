#!/usr/bin/env python3
"""Check exact-width x86-64 terminal argument transfers."""
import argparse
from pathlib import Path
import tempfile

from direct_host import direct_runner
from test_mir_x64_stack_forward import CASES, MASK, ROOT, TARGET, check, run


def integer_args(types, order, convert=False):
    params = ", ".join(f"a{i} {ty}" for i, (ty, _) in enumerate(types))
    result = [types[i] for i in order]
    moved = [f"a{i}" for i in order]
    if convert:
        result[0] = ("byte", 8)
        moved[0] += " as byte"
    dest = ", ".join(f"v{i} {ty}" for i, (ty, _) in enumerate(result))
    shown = "\n".join(f" print_u(v{i} as uint)" for i in range(len(order)))
    coeffs = [(j+259)*0x1008010201 for j in range(len(types))]
    values = ", ".join(
        f"(((i+7)*{factor})^(((i+{j})&1)<<63)) as {ty}"
        for j, ((ty, _), factor) in enumerate(zip(types, coeffs, strict=True))
    )
    source = f"""mut trace uint=0
sink({dest}) uint uses io state:
{shown}
 trace=trace*31+(v0 as uint)
 trace
relay({params}) uint uses io state: sink({", ".join(moved)})
main() uses io state:
 target=relay
 for i..{CASES}: print_u(target({values}))
"""
    trace, expected = 0, []
    for i in range(CASES):
        out = []
        for j, (ty, width) in zip(order, result, strict=True):
            raw = ((i+7)*coeffs[j]) ^ (((i+j)&1)<<63)
            value = raw & ((1 << width)-1)
            if ty.startswith("i") and value >> (width-1):
                value |= MASK ^ ((1 << width)-1)
            out.append(value)
        trace = (trace*31+out[0]) & MASK
        expected.extend((*out, trace))
    return source, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-execution", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT, test_driver=True)
    if runner is None:
        if args.require_execution:
            parser.error("x86-64 MIR terminal arguments need a Linux runner")
        print("SKIP x86-64 MIR terminal arguments need a Linux runner")
        return
    qq = args.qq.resolve()
    fixture = ROOT / "selfhost/src/mir_bridge_tail_types_test.qq"
    run(qq, "test", "-t", TARGET, "--verify-output", fixture)
    with tempfile.TemporaryDirectory(prefix="qq_mir_terminal_args_") as tmp:
        folder = Path(tmp)
        registers = (("i8", 8), ("byte", 8), ("i16", 16), ("half", 16), ("i32", 32), ("word", 32))
        stack = (*registers, ("i8", 8), ("uint", 64), ("int", 64))
        order = (6, 2, 1, 3, 8, 5, 0, 4, 7)
        for release in (False, True):
            mode = "release" if release else "checked"
            check(qq, runner, folder, f"int-regs-{mode}", *integer_args(registers, (5, 0, 4, 1, 3, 2)), 1, release)
            check(qq, runner, folder, f"int-stack-{mode}", *integer_args(stack, order), 1, release)
            check(qq, runner, folder, f"int-cast-{mode}", *integer_args(stack, order, convert=True), 0, release)
    print("Verified terminal integer arguments match direct x86-64 and C11")


if __name__ == "__main__":
    main()
