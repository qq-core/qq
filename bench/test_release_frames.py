#!/usr/bin/env python3
"""Walk saved frame pointers in ordinary optimized Linux binaries."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
FRAMES = {"x86_64-linux": ("rbp", 0), "aarch64-linux": ("x29", 0), "riscv64-linux": ("s0", -2)}

FIB = """fib(n uint) uint:
 if n<2: return n
 fib(n-1)+fib(n-2)

main() uses io:
 print_u(fib(5+args_len()))
"""
COLD = """say(n uint) uses io:
 print_u(n+1)
 print_u(n+2)

check(n uint) uint uses io:
 if n==1: say(n)
 n+3

main() uses io:
 print_u(check(args_len()))
"""
PAIR = """struct Pair: left,right str

index(s,p str) ?uint uses io:
 i=args_len()
 if i+p.len>s.len: return none
 i

pair(s,p str) ?Pair uses io:
 i=index(s,p)?
 Pair{left=s[..i] right=s[i+p.len..]}

main() uses io:
 if q=pair("q.q","."): print_u(q.left.len+q.right.len)
"""


def call_sites(objdump, exe, recursive):
    asm = subprocess.check_output([objdump, "-d", "-j", ".text", "--no-show-raw-insn", exe],
                                  text=True, timeout=10)
    code = [(int(addr, 16), op, args) for addr, op, args in
            re.findall(r"(?m)^ *([0-9a-f]+):[ \t]+([\w.]+)[ \t]*([^\n]*)$", asm)]
    entry = code[0][0]
    calls = []
    for (addr, op, args), (resume, _, _) in zip(code, code[1:]):
        if op in ("call", "callq", "bl", "jal"):
            dest = re.match(r"(?:ra,\s*)?(?:0x)?([0-9a-f]+)\b", args)
            if dest:
                calls.append((addr, resume, int(dest[1], 16)))
    if recursive:
        # The first recursive call stays a physical call. Its target may
        # bypass the base-case check and enter the slow path directly.
        inner, resume, _ = next(row for row in calls if entry <= row[2] < row[0])
        outer = [row[1] for row in calls if row[0] > inner and row[2] == entry][-1]
        return inner, outer, [resume] * 3
    # The cold call and the optional split each call the leading function.
    # Find the edge from main into the function between that callee and the call.
    inner = next(addr for addr, _, dest in calls if dest == entry)
    end = next(addr for addr, op, _ in code if op in ("ret", "retq"))
    outer = next(resume for addr, resume, dest in calls if addr > inner and end < dest <= inner)
    return inner, outer, []


@contextmanager
def inferior(exe, runner, expected):
    if not runner:
        yield [], "run"
        return
    socket = exe.with_suffix(".sock")
    with subprocess.Popen([*runner, "-g", socket.name, exe], cwd=exe.parent,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            until = time.monotonic() + 5
            while not socket.is_socket():
                if process.poll() is not None:
                    raise RuntimeError(process.stderr.read())
                if time.monotonic() >= until:
                    raise RuntimeError(f"QEMU did not open {socket.name}")
                time.sleep(0.01)
            yield [f"target remote ./{socket.name}"], "continue"
            out, err = process.communicate(timeout=5)
            assert (process.returncode, out, err) == (0, expected, ""), (process.returncode, out, err)
        finally:
            if process.poll() is None:
                process.kill()
            socket.unlink(missing_ok=True)


def check(qq, objdump, gdb, runner, target, root, name, source, expected):
    src = root / f"{name}.qq"
    src.write_text(source)
    exe = root / f"{name}-{target}"
    subprocess.run([qq, "build", "--release", "--verify-output", "-t", target, "-o", exe, src],
                   cwd=root, check=True, timeout=45)
    inner, outer, returns = call_sites(objdump, exe, name == "fib")
    reg, offset = FRAMES[target]
    script = exe.with_suffix(".gdb")
    with inferior(exe, runner, expected) as (setup, start):
        cmds = ["set disable-randomization off", *setup, f"break *{inner:#x}", f"break *{outer:#x}"]
        if returns:
            cmds.append(f"ignore 1 {len(returns)}")
        # Walk ABI records directly. GDB can synthesize frames from code
        # even when the actual frame pointer chain skips the current caller.
        cmds += [start, 'printf "pc=%lx\\n", $pc', f"set $chain=(unsigned long *)${reg}", "set $i=0",
                 f"while $chain && $i<{len(returns) + 1}",
                 f'printf "saved=%lx\\n", $chain[{offset + 1}]',
                 f"set $chain=(unsigned long *)$chain[{offset}]", "set $i=$i+1", "end",
                 'printf "main_fp=%lx\\n", $chain', "disable 1", "continue", 'printf "pc=%lx\\n", $pc',
                 f'printf "main_fp=%lx\\n", ${reg}', "disable 2", "continue", 'printf "exit=%d\\n", $_exitcode']
        script.write_text("\n".join(cmds) + "\n")
        res = subprocess.run([gdb, "-nx", "-batch", "-iex", "set auto-load off", "-x", script, exe],
                             cwd=root, capture_output=True, text=True, timeout=25)
        assert res.returncode == 0 and "exit=0" in res.stdout, (exe.name, res.stdout, res.stderr)
        if not runner:
            assert expected in res.stdout, (exe.name, res.stdout)
    pcs = [int(pc, 16) for pc in re.findall(r"(?m)^pc=([0-9a-f]+)$", res.stdout)]
    assert pcs == [inner, outer], (exe.name, pcs)
    saved = [int(pc, 16) for pc in re.findall(r"(?m)^saved=([0-9a-f]+)$", res.stdout)]
    fp = [int(pc, 16) for pc in re.findall(r"(?m)^main_fp=([0-9a-f]+)$", res.stdout)]
    wanted = returns + [outer]
    if saved != wanted or len(fp) != 2 or fp[0] == 0 or fp[0] != fp[1]:
        print(f"FAIL {target} {name} saved PCs {list(map(hex, saved))}, "
              f"expected {list(map(hex, wanted))}, main frame pointers {list(map(hex, fp))}")
        return False
    print(f"PASS {target} {name} frame chain and caller restoration")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=FRAMES, action="append", help="require a specific Linux target")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C", DEBUGINFOD_URLS="")
    failures = 0
    with tempfile.TemporaryDirectory(prefix="qq_frames_") as work:
        for target in args.target or FRAMES:
            runner = direct_runner(target, ROOT)
            gdb = "gdb" if runner == () else "gdb-multiarch"
            if runner is None or (runner and "qemu-" not in Path(runner[0]).name) or not shutil.which(gdb):
                reason = f"{target} requires {gdb} and native execution or QEMU user mode"
                if args.target:
                    parser.error(reason)
                print(f"SKIP {reason}")
                continue
            cases = [("fib", FIB, "8\n")]
            if target == "aarch64-linux":
                cases += [("cold", COLD, "2\n3\n4\n"), ("pair", PAIR, "2\n")]
            for name, source, expected in cases:
                failures += not check(args.qq.resolve(), args.objdump, gdb, runner, target, Path(work),
                                      name, source, expected)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
