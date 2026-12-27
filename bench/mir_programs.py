"""Shared complete-program checks for the C11 and Wasm MIR callers."""
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess

import test_backend_parity as parity
from test_shared_mir import ROOT, run

# Use a fresh checked program per emission. As in the CLI, lower errors and
# materialize temporary owners before either emitter sees the program.
DRIVER = """import ast;import load;import chk;import err_runtime;import drop_emit
import cgen;import wasm_gen;import std/vec

main() int uses io alloc mem:
 if os.argc()!=5: return 2
 use ctx=ast.ctx_new()
 use files=vec.new<str>()
 files.push(os.argv(1))
 if !load.load_files(&ctx,&files): return 2
 use sm=chk.check(&ctx)
 if ctx.errs!=0||sm.main_fn==ast.NO||err_runtime.prepare_issue(&sm)!=none: return 1
 drop_emit.materialize_views(&sm)
 count=0
 mir ?*uint=if os.argv(3)=="mir": &count else: none
 if os.argv(2) in "wasm","wasi":
  use names=vec.new<str>()
  use out=wasm_gen.emit_wasm_ex(&sm,sm.main_fn,true,false,false,false,names,os.argv(2)=="wasi",mir=mir)
  if !out.ok {io.eprintln(out.err);return 1}
  fs.write_all(os.argv(4),out.data.as_str()) !_: return 2
 else:
  code=cgen.emit_c_ex(&sm,sm.main_fn,true,false,false,strip_traps=os.argv(2)=="strip",mir=mir)
  fs.write_all(os.argv(4),code) !_: return 2
 print_u(count)
 0
"""

# Only the selected body needs the bounds, division and remainder helpers.
# The direct caller contributes the first trap site and passes the record by value.
HELPER = """struct Params: unused uint,divide bool,skip,base uint
value(p Params,s str,i,d uint) uint:
 x=p.base+(s[i] as uint)
 if p.divide:
  return x/d
 x%d
"""
MAIN = """import helper
main() int uses io panic:
 n=args_len()
 print_u(123)
 assert(n!=6)
 f fn(helper.Params,str,uint,uint) uint=helper.value
 p=helper.Params{42,n&1!=0,17,0xffff_ffff_ffff_ffdf}
 i=if n<5: n&1 else: 2
 print_u(f(p,"aZ",i,if n<3: 7 else: 0))
 47
"""
# Both functions have observable I/O even if the emitter learns to select optional returns.
FALLBACK = """read(s str,i uint) ?uint uses io:
 print_u(i)
 v=s?[i] else return none
 v as uint
main() int uses io:
 print_u(read("ab",args_len())??7)
 0
"""


@dataclass(frozen=True)
class Outcome:
    status: int
    output: bytes
    diagnostic: bytes = b""
    error: int | str | None = None


def outputs(mode):
    # Unsigned addition wraps to 57 or 64. The fifth run checks bounds before division by zero.
    yield Outcome(47, b"123\n8\n")
    yield Outcome(47, b"123\n1\n")
    for code, reason, site in ((16, "div0", "helper.qq:5"), (16, "div0", "helper.qq:6"),
                               (5, "bounds", "helper.qq:3"), (1, "assert", "main.qq:5")):
        text = f"qq trap 0x{code:02x} ({reason}) at {site}\n"
        if mode == "wasi":
            text = f"qq trap 0x{code:08x}\n"
        elif mode == "strip":
            text = f"qq trap 0x{code:x}\n"
        yield Outcome(1, b"123\n", text.encode(), code)


def build_driver(qq, tmp):
    os.environ["QQ_STD"] = str(ROOT / "std")
    # Compiler preparation functions are package-private.
    package = tmp / "selfhost"
    shutil.copytree(ROOT / "selfhost", package, symlinks=True)
    driver = package / "src/mir_program_driver.qq"
    driver.write_text(DRIVER, encoding="utf-8")
    for name, src in (("helper", HELPER), ("main", MAIN), ("fallback", FALLBACK)):
        (tmp / f"{name}.qq").write_text(src, encoding="utf-8")
    exe = tmp / "emit"
    run(qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", exe, driver)
    return exe


def scenarios(tmp, mode):
    yield tmp / "main.qq", True, list(outputs(mode))
    if mode == "strip":
        return
    yield tmp / "fallback.qq", False, [Outcome(0, b"1\n98\n"), Outcome(0, b"2\n7\n")]
    target = "wasm32-wasi" if mode == "wasi" else "selfhost-c11"
    lines = (ROOT / parity.SOURCE).read_text(encoding="utf-8").splitlines()
    yield Path(parity.SOURCE), True, [
        Outcome(47 if error is None else 1, output, parity.diagnostics(target, i, error, lines), error)
        for i, (_, output, error) in enumerate(parity.CASES, 1)
    ]


def programs(driver, tmp, mode):
    suffix = "wasm" if mode in ("wasm", "wasi") else "c"
    for source, selected, expected in scenarios(tmp, mode):
        direct, mir = (tmp / f"{source.stem}-{mode}-{kind}.{suffix}" for kind in ("direct", "mir"))
        ordinary = run(driver, source, mode, "direct", direct)
        count = run(driver, source, mode, "mir", mir)
        if ordinary != "0\n" or not count.strip().isdecimal() or (int(count) > 0) != selected:
            raise ValueError(f"{source} {mode} unexpected selection counts {ordinary!r} {count!r}")
        if source.name == "main.qq" and int(count) != 1:
            raise ValueError(f"{mode} expected the helper alone to be selected")
        if not direct.stat().st_size or (direct.read_bytes() != mir.read_bytes()) != selected:
            raise ValueError(f"{source} {mode} selection count disagrees with emitted bytes")
        yield source, (direct, mir) if selected else (direct,), expected


def exercise(command, cases):
    for i, expected in enumerate(cases):
        result = subprocess.run([*command, *(["x"] * i)], capture_output=True, timeout=15)
        actual = result.returncode, result.stdout, result.stderr
        if actual != (expected.status, expected.output, expected.diagnostic):
            raise ValueError(f"{command[-1]} argc={i + 1} expected {expected!r}, got {actual!r}")
