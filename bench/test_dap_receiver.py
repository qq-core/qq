"""Inspect mutable record and enum receivers in qq debug builds."""

import argparse
import re
import shutil
import tempfile
from pathlib import Path

from direct_host import direct_runner
from test_dap import ROOT, session
from test_dap_dwarf import FRAMES, run, run_gdb
from test_dap_values import inspect

PROGRAM = """struct Account: balance,fee uint
enum State: Empty,Ready
struct Zero: data byte[0]

Account.credit(amount uint) uint:
 balance+=amount
 total=balance+fee
 total

Account.delta(self uint) uint:
 balance+self

Zero.echo(n uint) uint:
 n

State.is_ready() bool:
 ready=(*self)==State.Ready
 ready

main() uses io:
 account=Account{35,2}
 print_u(account.credit(7))
 print_u(account.balance)
 state=State.Ready
 assert(state.is_ready())
 assert(account.delta(3)==account.balance+3)
 zero Zero
 assert(zero.echo(4)==4)
"""
CREDIT = PROGRAM.splitlines().index(" total=balance+fee") + 1
READY = PROGRAM.splitlines().index(" ready=(*self)==State.Ready") + 1
DELTA = PROGRAM.splitlines().index(" balance+self") + 1


def editor(opts, source, direct):
    for line in (CREDIT, READY, DELTA):
        with session(opts, source.parent) as client:
            thread, top = client.stop_at(str(source), source, line, direct=direct)
            found, _ = inspect(client, top)
            assert "self" in found, (top, found)
            if line == CREDIT:
                assert found["amount"]["value"] == "7", found
                assert client.watch(top, "*self") == "{balance, fee}"
                assert client.watch(top, "self->qqm_balance") == "42"
                assert client.watch(top, "self->qqm_fee") == "2"
            elif line == READY:
                assert client.watch(top, "(int)*self") == "1"
            else:
                assert client.watch(top, "self") == "3", found
            client.finish(thread)


def target(qq, source, arch, inspect_only):
    exe = source.with_name(arch)
    run(qq, "build", "-g", "-O0", "-t", arch, "--verify-output", "-o", exe, source)
    if shutil.which("llvm-dwarfdump"):
        verification = run("llvm-dwarfdump", "--verify", exe)
        assert "DW_CHILDREN_yes" not in verification, verification
    info = run("readelf", "--debug-dump=info", exe)
    for name in ("Account.credit", "State.is_ready", "Account.delta", "Zero.echo"):
        method = info.split(f": {name}\n", 1)[1].split("DW_TAG_subprogram", 1)[0]
        assert len(re.findall(r"(?m)DW_AT_name\s*:\s*self$", method)) == 1, method
    if inspect_only:
        print("PASS", arch, "receiver declarations")
        return
    runner = direct_runner(arch, ROOT)
    assert runner is not None
    assert run(*runner, exe) == "44\n42\n"
    # A write through self must change the caller's object, not a temporary.
    breaks = [f"break {source.name}:{line}" for line in (CREDIT, READY)]
    actions = [
        r'printf "credit=%lu+%lu\n", self->qqm_balance, self->qqm_fee',
        "set var self->qqm_balance=80",
        "continue",
        r'printf "ready=%d\n", (int)*self',
        "continue",
    ]
    result = run_gdb(exe, runner, breaks, actions, "82\n80\n")
    assert "credit=42+2" in result and "ready=1" in result, result
    print("PASS", arch, "receiver identity and live edit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["lldb", "gdb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--qemu-gdb", action="store_true")
    group.add_argument("--inspect-only", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq receiver ") as td:
        source = Path(td) / "main.qq"
        source.write_text(PROGRAM, encoding="utf-8")
        if not opts.inspect_only:
            editor(opts, source, direct=True)
            editor(opts, source, direct=False)
            print("PASS", opts.adapter, "record and enum receiver watches")
        if opts.qemu_gdb or opts.inspect_only:
            for arch in FRAMES:
                target(opts.qq, source, arch, opts.inspect_only)


if __name__ == "__main__":
    main()
