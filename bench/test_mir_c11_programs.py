#!/usr/bin/env python3
"""Compile and run whole programs through the ordinary and MIR C11 emitters."""
import argparse
from pathlib import Path
import tempfile

from mir_programs import build_driver, exercise, programs, trap_text
from test_backend_parity import C11_FLAGS
from test_mirv2_c11_arrays import execute
from test_shared_mir import ROOT, run


STRICT = """struct Params: unused uint,divide bool,skip,base uint
compute(i,d uint,divide bool) int:
 p=Params{42,divide,17,0xffff_ffff_ffff_ffdf}
 s byte[2]=[97,90]
 x=p.base+(s[i] as uint)
 if p.divide: return (x/d) as int
 (x%d) as int

"""


def verified(qq, tmp, mode, flags):
    source = tmp / "checked.qq"
    for index, divisor, divide, status, error in (
        (1, 7, "true", 8, b""), (0, 7, "false", 1, b""),
        (1, 0, "true", 1, trap_text(mode, 16, "div0", "checked.qq:6")),
        (1, 0, "false", 1, trap_text(mode, 16, "div0", "checked.qq:7")),
        (2, 0, "true", 1, trap_text(mode, 5, "bounds", "checked.qq:5")),
    ):
        source.write_text(STRICT + f"main() int: compute({index},{divisor},{divide})\n", encoding="utf-8")
        ordinary = execute(qq, "clang", tmp, source, flags, None)
        checked = execute(qq, "clang", tmp, source, flags, 2)
        if checked != ordinary or checked != (status, b"", error):
            raise ValueError(f"{index=} {divisor=} {divide=} expected {(status, error)!r}, "
                             f"ordinary={ordinary!r}, MIR={checked!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq_c11_mir_") as td:
        tmp = Path(td).resolve()
        driver = build_driver(qq, tmp)
        runs = 0
        for mode in ("full", "strip"):
            flags = ("--release",) if mode == "full" else ("--release", "--strip-traps")
            for source, (path,), cases in programs(driver, tmp, mode):
                plain = tmp / "cli.c"
                run(qq, "build", *flags, "-t", "c11", "-o", plain, source)
                if plain.read_bytes() != path.read_bytes():
                    raise ValueError(f"{source} ordinary C11 emission differs from the CLI")
                exe = path.with_suffix(".exe")
                run("clang", *C11_FLAGS, "-pedantic-errors", "-fsanitize=undefined",
                    "-fno-sanitize-recover=all", path, "-lm", "-pthread", "-o", exe)
                exercise([exe], cases)
                runs += len(cases)
            verified(qq, tmp, mode, flags)
    print(f"PASS {runs} ordinary C11 runs and 10 verified pairs with full and stripped traps")


if __name__ == "__main__":
    main()
