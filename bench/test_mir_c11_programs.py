#!/usr/bin/env python3
"""Compile and run whole programs through the ordinary and MIR C11 emitters."""
import argparse
from pathlib import Path
import tempfile

from mir_programs import build_driver, exercise, programs
from test_backend_parity import C11_FLAGS
from test_shared_mir import ROOT, run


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
            for source, paths, cases in programs(driver, tmp, mode):
                if mode == "full":
                    plain = tmp / "cli.c"
                    run(qq, "build", "--release", "-t", "c11", "-o", plain, source)
                    if plain.read_bytes() != paths[0].read_bytes():
                        raise ValueError(f"{source} ordinary C11 emission differs from the CLI")
                for path in paths:
                    exe = path.with_suffix(".exe")
                    run("clang", *C11_FLAGS, "-pedantic-errors", "-fsanitize=undefined",
                        "-fno-sanitize-recover=all", path, "-lm", "-pthread", "-o", exe)
                    exercise([exe], cases)
                    runs += len(cases)
    print(f"PASS {runs} C11 executions with MIR selection, ordinary release, stripped traps and exact fallback")


if __name__ == "__main__":
    main()
