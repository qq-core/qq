#!/usr/bin/env python3
"""Compile and run whole programs through the ordinary and MIR C11 emitters."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from test_shared_mir import ROOT, run

# The production caller takes an optional selection counter. Exercise both routes
# on fresh checked programs so one emission cannot prime the other's runtime flags.
DRIVER = """import ast;import load;import chk;import cgen;import std/vec

main() int uses io alloc mem:
 if os.argc()!=4: return 2
 use ctx=ast.ctx_new()
 use files=vec.new<str>()
 files.push(os.argv(1))
 if !load.load_files(&ctx,&files): return 2
 use sm=chk.check(&ctx)
 if ctx.errs!=0||sm.main_fn==ast.NO: return 1
 count=0
 code=cgen.emit_c_ex(&sm,sm.main_fn,true,false,false,strip_traps=os.argv(2)=="strip",
  mir=if os.argv(3)=="mir": &count else: none)
 print_u(count)
 if !io.write_all_fd(1,code): return 2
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
FALLBACK = """read(s str,i uint) ?uint:
 v=s?[i] else return none
 v as uint
main() int uses io:
 print_u(read("ab",args_len())??7)
 0
"""


def emit(driver, src, mode, mir, selected):
    count, sep, code = run(driver, src, mode, "mir" if mir else "direct").partition("\n")
    if count != str(selected) or not sep or not code:
        raise ValueError(f"{src.name} {mode} mir={mir} expected {selected} selections, got {count!r}")
    return code


def exercise(path, code, cases):
    path.write_text(code, encoding="utf-8")
    exe = path.with_suffix(".exe")
    run("clang", "-std=c11", "-O2", "-pedantic-errors", "-fsanitize=undefined", "-fno-sanitize-recover=all",
        path, "-lm", "-pthread", "-o", exe)
    for i, expected in enumerate(cases):
        result = subprocess.run([exe, *(["x"] * i)], capture_output=True, timeout=10)
        actual = result.returncode, result.stdout, result.stderr
        if actual != expected:
            raise ValueError(f"{path.name} argc={i + 1} expected {expected!r}, got {actual!r}")


def outputs(mode):
    # Unsigned addition wraps to 57 or 64. The fifth run checks bounds before division by zero.
    yield 47, b"123\n8\n", b""
    yield 47, b"123\n1\n", b""
    for code, reason, site in ((16, "div0", "helper.qq:5"), (16, "div0", "helper.qq:6"),
                               (5, "bounds", "helper.qq:3"), (1, "assert", "main.qq:5")):
        text = f"qq trap 0x{code:02x} ({reason}) at {site}\n"
        if mode == "strip":
            text = f"qq trap 0x{code:x}\n"
        yield 1, b"123\n", text.encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq_c11_mir_") as td:
        tmp = Path(td)
        for name, src in (("driver", DRIVER), ("helper", HELPER), ("main", MAIN), ("fallback", FALLBACK)):
            (tmp / f"{name}.qq").write_text(src, encoding="utf-8")
        driver = tmp / "driver"
        run(args.qq.resolve(), "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", driver,
            "selfhost/src/cgen.qq", tmp / "driver.qq")
        for mode in ("full", "strip"):
            direct = emit(driver, tmp / "main.qq", mode, False, 0)
            selected = emit(driver, tmp / "main.qq", mode, True, 1)
            if direct == selected:
                raise ValueError(f"{mode} counted selection without changing the C program")
            exercise(tmp / f"{mode}-direct.c", direct, outputs(mode))
            exercise(tmp / f"{mode}-mir.c", selected, outputs(mode))
        src = tmp / "fallback.qq"
        fallback = emit(driver, src, "full", True, 0)
        if fallback != emit(driver, src, "full", False, 0):
            raise ValueError("MIR fallback changed the C program")
        exercise(tmp / "fallback.c", fallback, [(0, b"98\n", b""), (0, b"7\n", b"")])
    print("PASS C11 MIR selection, ordinary release, stripped traps and exact fallback")


if __name__ == "__main__":
    main()
