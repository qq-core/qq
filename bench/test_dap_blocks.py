"""Check lexical scopes, initialization and live writes in Linux ELF64 debug builds."""

import argparse
import re
import shutil
import tempfile
from pathlib import Path

from direct_host import direct_runner
from test_dap import ROOT, session
from test_dap_dwarf import FRAMES, run, run_gdb
from test_dap_values import inspect

PROGRAM = """import std/vec

previous(later uint) uint: later-1

probe(n uint) uint uses alloc:
 total=0
 if n>0:
  outer=n+2
  use nums=vec.from<uint>([outer,n])
  if outer!=0:
   inner=nums[0]+nums[1]
   if n>30: return inner
   total+=inner
  total+=outer
 else:
  sibling=n+1
  total+=sibling
 while total<16:
  extra=total+1
  total+=extra
 result=total+1
 result

shadow(n uint) uint uses io:
 x=n+1
 defer: print_u(x)
 later=n+20
 if n>0:
  x uint=n+30
  return x
 later

main() uses io alloc:
 print_u(shadow(previous(2)))
 print_u(probe(2))
 print_u(probe(0))
 print_u(probe(42))
"""
NAMES = {"x", "later", "outer", "nums", "inner", "sibling", "extra", "result"}


def line(statement):
    return next(i for i, text in enumerate(PROGRAM.splitlines(), 1) if text.strip() == statement)


STOPS = [
    ("previous(later uint) uint: later-1", {"later": 2}),
    ("return x", {"x": 31, "later": 21}),
    ("defer: print_u(x)", {"x": 2}),
    ("use nums=vec.from<uint>([outer,n])", {"outer": 4}),
    ("inner=nums[0]+nums[1]", {"outer": 4, "nums": 2}),
    ("total+=inner", {"outer": 4, "nums": 2, "inner": 6}),
    ("total+=outer", {"outer": 4, "nums": 2}),
    ("extra=total+1", {}),
    ("total+=extra", {"extra": 11}),
    ("result=total+1", {}),
    ("result", {"result": 22}),
    ("total+=sibling", {"sibling": 1}),
    ("extra=total+1", {}),
    ("total+=extra", {"extra": 2}),
    ("extra=total+1", {}),
    ("total+=extra", {"extra": 4}),
]


def editor(opts, source):
    with session(opts, source.parent) as client:
        token = client.send("launch", program=str(source), direct=True)
        client.event("initialized")

        def points(lines):
            client.request("setBreakpoints", source={"path": str(source)}, breakpoints=[{"line": n} for n in lines])

        points(sorted({line(text) for text, _ in STOPS}))
        client.request("configurationDone")
        client.response(token)
        for i, (text, expected) in enumerate(STOPS):
            thread = client.event("stopped")["threadId"]
            top = client.request("stackTrace", threadId=thread)["stackFrames"][0]
            if not (top["line"] == line(text) and Path(top["source"]["path"]).samefile(source)):
                raise AssertionError(top)
            found, _ = inspect(client, top)
            # LLDB adds an address to the display names of shadowed locals.
            # The source expression must still read the innermost binding.
            names = {row.get("evaluateName", key) for key, row in found.items()}
            if not (NAMES.intersection(names) == set(expected)):
                raise AssertionError((text, expected, found))
            for name, value in expected.items():
                if name == "nums":
                    if not (found[name]["value"].startswith(f"Vec<uint> (len {value},")):
                        raise AssertionError(found)
                else:
                    if not (int(client.watch(top, name)) == value):
                        raise AssertionError((text, found))
            if i + 1 < len(STOPS):
                client.request("continue", threadId=thread)
            else:
                points([])
                client.finish(thread)


def target(qq, source, arch, inspect_only):
    exe = source.with_name(arch)
    run(qq, "build", "-g", "-O0", "-t", arch, "--verify-output", "-o", exe, source)
    if shutil.which("llvm-dwarfdump"):
        run("llvm-dwarfdump", "--verify", exe)
        # The declaration and statement share a line. The argument is
        # available only at the second PC, after the parameter store.
        rows = run("llvm-dwarfdump", "--debug-line", exe)
        first = line(STOPS[0][0])
        if not (re.search(rf"(?m)^0x[0-9a-fA-F]+\s+{first}\s.*\bprologue_end\b", rows)):
            raise AssertionError(rows)
    info = run("readelf", "--debug-dump=info", exe)
    probe = info.split(": probe\n", 1)[1].split("DW_TAG_subprogram", 1)[0]
    names = set(re.findall(r"(?m)DW_AT_name\s*:\s*(\w+)$", probe))
    if not (NAMES - {"x", "later"} <= names):
        raise AssertionError((arch, names))
    if inspect_only:
        print("PASS", arch, "block declarations")
        return
    runner = direct_runner(arch, ROOT)
    if not (runner is not None):
        raise AssertionError()
    if not (run(*runner, exe) == "2\n31\n22\n32\n86\n"):
        raise AssertionError()
    stops = [STOPS[i] for i in (0, 2, 5, 6, 11)]
    breaks = [f"break {source.name}:{line(stmt)}" for stmt, _ in stops]
    # Change the binding captured by defer, even when an inner x shadows it at return.
    actions = ["info args", "continue", "info locals", "set variable x=42", "continue"]
    actions += [
        "info locals",
        "set variable inner=11",
        "continue",
        "info locals",
        "continue",
        "info locals",
        "continue",
    ]
    log = run_gdb(exe, runner, breaks, actions, "42\n31\n32\n32\n86\n")
    blocks = re.split(r"(?m)^Breakpoint \d+(?:\.\d+)?, ", log)[1:]
    if not (re.search(r"(?m)^later = 2$", blocks[0])):
        raise AssertionError(blocks[0])
    for block, (_, expected) in zip(blocks, stops, strict=True):
        names = set(re.findall(r"(?m)^(\w+) = ", block))
        if not (NAMES.intersection(names) == set(expected)):
            raise AssertionError((expected, block))
    print("PASS", arch, "block visibility and live edit")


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
    with tempfile.TemporaryDirectory(prefix="qq scopes ") as td:
        source = Path(td) / "main.qq"
        source.write_text(PROGRAM, encoding="utf-8")
        if not opts.inspect_only:
            editor(opts, source)
            print("PASS", opts.adapter, "block visibility and watches")
        if opts.qemu_gdb or opts.inspect_only:
            for arch in FRAMES:
                target(opts.qq, source, arch, opts.inspect_only)


if __name__ == "__main__":
    main()
