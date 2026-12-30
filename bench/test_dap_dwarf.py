#!/usr/bin/env python3
"""Check live, typed parameters and locals in unoptimized Linux ELF64 builds."""

import argparse
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from direct_host import direct_runner
from test_direct_pthread import runner_for

ROOT = Path(__file__).resolve().parents[1]
FRAMES = {"x86_64-linux": 6, "aarch64-linux": 29, "riscv64-linux": 8}
SOURCE = """probe(incoming uint,offset int,enabled bool,digit byte,weight f64) uint:
 doubled=42
 doubled=incoming*2
 if doubled==0: return 0
 total uint=doubled+5
 assert(enabled&&offset==-21&&digit==65&&weight==1.5)
 total

main() uses io:
 print_u(probe(args_len()+5,-21,true,65,1.5))
"""
CALLS = """probe(n uint) uint:
 x=(n+1)*(n+7)
 y=x+1
 y

twice(n uint) uint:
 n*2

positive(n uint) bool:
 n>0

opt(n uint) ?uint:
 if n==0: return none
 n+1

guarded(n uint)!empty:
 n>0 else empty

main() uses io:
 n=args_len()+5
 print_u((n+51)+probe(n))
 guarded(n) catch { empty: print_u(100) }
 x=twice(n)
 if positive(x):
  if r=opt(x): print_u(r)
"""
LINES = (2, 3, 5, 6)
PARAMS = {"incoming": "6", "offset": "-21", "enabled": "true", "digit": "65 'A'", "weight": "1.5"}
TYPES = {"incoming": "uint", "offset": "int", "enabled": "bool", "digit": "byte", "weight": "f64"}


def run(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=45, check=False)
    if result.returncode:
        raise AssertionError(result)
    return result.stdout


def inspect(exe, target, optimized, hosted):
    sections = set(run("readelf", "-WS", exe).split())
    required = {".debug_info", ".eh_frame", ".eh_frame_hdr"}
    if (".interp" in sections) != hosted or (".debug_loc" in sections) == optimized or not required <= sections:
        raise AssertionError((exe, sections))
    if hosted and "GNU_EH_FRAME" not in run("readelf", "-Wl", exe):
        raise AssertionError(exe)
    info = run("readelf", "--debug-dump=info", exe)
    if shutil.which("llvm-dwarfdump"):
        run("llvm-dwarfdump", "--verify", exe)
    if optimized:
        assert "DW_TAG_variable" not in info and "DW_TAG_formal_parameter" not in info, info
        return
    if f"DW_OP_reg{FRAMES[target]} " not in info:
        raise AssertionError(info)
    assert info.count("DW_TAG_formal_parameter") == 5 and info.count("DW_TAG_variable") == 2, info
    assert info.count("DW_TAG_lexical_block") == 2 and info.count("DW_TAG_typedef") == 5, info
    # Compare location-list boundaries to a separate source of function extents.
    sym = next(row.split() for row in run("readelf", "-Ws", exe).splitlines() if row.endswith(" probe"))
    pc, size = int(sym[1], 16), int(sym[2])
    loc = run("readelf", "--debug-dump=loc", exe)
    bounds = re.findall(r"([\da-f]+)\s+([\da-f]+)\s+\(DW_OP_fbreg:", loc)
    # AArch64 shares the epilogue. The other two targets restore the frame
    # before the early return, leaving a hole in all but the final local.
    exits = 1 if target == "aarch64-linux" else 2
    assert len(bounds) == exits * (len(PARAMS) + 1) + 1, loc
    assert all(pc < int(lo, 16) < int(hi, 16) < pc + size for lo, hi in bounds), loc
    slots = [int(x) for x in re.findall(r"DW_OP_fbreg: (-?\d+)", info + loc)]
    assert len(set(slots)) == 7 and all((x > 0 if target == "aarch64-linux" else x < 0) for x in slots), slots


def snapshots(stops, lldb=False):
    # Each breakpoint stops before the statement. No value may appear early.
    assert len(stops) == len(LINES), stops
    expected = PARAMS.copy()
    if lldb:
        expected["digit"] = "'A'"
    for line, stop in zip(LINES, stops, strict=True):
        # Even a store immediately overwritten on the next line must be observable.
        if line == 3:
            expected["doubled"] = "42"
        if line == 5:
            expected["doubled"] = "12"
        if line == 6:
            if not lldb:
                expected["doubled"] = "20"
            expected["total"] = "17" if lldb else "25"
        rows = re.findall(r"(?m)^(?:\((\w+)\) )?(\w+) = (.+)$", stop)
        assert {name: value for _, name, value in rows} == expected, (line, stop)
        if lldb:
            assert all(ty == TYPES.get(name, "uint") for ty, name, _ in rows), stop


@contextmanager
def debugger(exe, runner, expected):
    if not runner:
        yield "gdb", ["set disable-randomization off"], "run"
        return
    # Use a private Unix socket so parallel debugger tests never share a port.
    endpoint = exe.with_suffix(".sock")
    with subprocess.Popen(
        [*runner, "-g", endpoint.name, exe], cwd=exe.parent, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as process:
        try:
            deadline = time.monotonic() + 5
            while not endpoint.is_socket():
                if process.poll() is not None:
                    raise RuntimeError(process.stderr.read())
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"QEMU did not open {endpoint}")
                time.sleep(0.01)
            yield "gdb-multiarch", [f"target remote ./{endpoint.name}"], "continue"
            out, err = process.communicate(timeout=5)
            assert (process.returncode, out, err) == (0, expected, ""), (process.returncode, out, err)
        finally:
            if process.poll() is None:
                process.kill()
            endpoint.unlink(missing_ok=True)


def run_gdb(exe, runner, breaks, actions, expected):
    with debugger(exe, runner, expected) as (gdb, setup, start):
        commands = [*setup, *breaks, start, *actions]
        output = run(
            gdb,
            "-nx",
            "-q",
            "-batch",
            "-iex",
            "set auto-load off",
            exe,
            *(x for command in commands for x in ("-ex", command)),
            cwd=exe.parent,
        )
    assert "exited normally" in output, output
    if not runner:
        assert re.findall(r"(?m)^\d+$", output) == expected.splitlines(), output
    return output


def check_calls(qq, source, target, runner):
    # Planning must treat probe as a real call or the left operand can be
    # overwritten. A debugger edit must also reach the next source load.
    path = source.with_name("calls.qq")
    path.write_text(CALLS)
    exe = source.parent / (target + ".calls")
    run(qq, "build", "-t", target, "-g", "-O0", "--verify-output", "-o", exe, path)
    assert run(*runner, exe) == "149\n13\n"
    lines = (3, 17, 7, 10, 13)
    breaks = [f"break calls.qq:{line}" for line in lines]
    actions = ["info locals", "set variable x=25", "continue"]
    for _ in lines[1:]:
        actions.extend(["info args", "continue"])
    out = run_gdb(exe, runner, breaks, actions, "83\n13\n")
    assert "x = 91" in out, out
    assert re.findall(r"(?m)^n = (\d+)$", out) == ["6", "6", "12", "12"], out


def check_gdb(exe, runner):
    breaks = ["break *probe", *(f"break slots.qq:{n}" for n in LINES)]
    commands = []
    for line in (0, *LINES):
        commands.extend([r"echo BEGIN\n", "info args", "info locals", r"echo END\n"])
        if line == 5:
            commands.append("set variable doubled=20")
        commands.append("continue")
    output = run_gdb(exe, runner, breaks, commands, "25\n")
    stops = re.findall(r"BEGIN\n(.*?)END\n", output, re.DOTALL)
    assert len(stops) == len(LINES) + 1, output
    # At entry the incoming registers have not been saved into the frame yet.
    assert all(f"{name} = <optimized out>" in stops[0] for name in PARAMS), stops[0]
    snapshots(stops[1:])


def check_lldb(exe, lldb):
    commands = [
        "settings set target.disable-aslr false",
        *(f"breakpoint set --file slots.qq --line {n}" for n in LINES),
        "run",
    ]
    commands += ["frame variable", "continue"] * len(LINES)
    output = run(
        lldb, "--no-lldbinit", "-b", *(x for command in commands for x in ("-o", command)), exe, cwd=exe.parent
    )
    assert "exited with status = 0" in output, output
    snapshots(re.findall(r"\(lldb\) frame variable\n(.*?)\(lldb\)", output, re.DOTALL), lldb=True)


def check(qq, source, target, remote, lldb, inspect_only, hosted=False):
    runner = None
    if not inspect_only:
        runner = runner_for(target, Path("/usr") / (target + "-gnu")) if hosted else direct_runner(target, ROOT)
    flags = ("-l", "c") if hosted else ()
    debug = source.parent / (target + ("-hosted" if hosted else ""))
    for mode, exe in (("-O0", debug), ("--release", debug.with_suffix(".release"))):
        run(qq, "build", "-t", target, "-g", mode, *flags, "--verify-output", "-o", exe, source)
        inspect(exe, target, mode == "--release", hosted)
        if runner is not None and run(*runner, exe) != "17\n":
            raise AssertionError(exe)
    checks = ["DWARF"]
    if runner == ():
        check_gdb(debug, runner)
        checks.append("GDB")
        if lldb:
            check_lldb(debug, lldb)
            checks.append("LLDB")
    elif remote:
        assert runner and "qemu" in runner[0], f"QEMU unavailable for {target}"
        check_gdb(debug, runner)
        checks.append("GDB under QEMU")
    if not hosted and (runner == () or remote):
        check_calls(qq, source, target, runner)
    print("PASS", debug.name, ", ".join(checks))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--qemu-gdb", action="store_true", help="debug foreign architectures with gdb-multiarch")
    group.add_argument("--inspect-only", action="store_true", help="read DWARF without running a target")
    parser.add_argument("--lldb", type=Path, default=shutil.which("lldb"), help="path to the native LLDB executable")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C", DEBUGINFOD_URLS="")
    with tempfile.TemporaryDirectory(prefix="qq_dwarf_") as work:
        source = Path(work) / "slots.qq"
        source.write_text(SOURCE)
        lldb = args.lldb.absolute() if args.lldb else None
        for target in FRAMES:
            for hosted in (False,) if target == "riscv64-linux" else (False, True):
                check(args.qq.absolute(), source, target, args.qemu_gdb, lldb, args.inspect_only, hosted)


if __name__ == "__main__":
    main()
