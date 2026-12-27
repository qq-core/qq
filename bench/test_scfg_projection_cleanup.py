#!/usr/bin/env python3
"""Check scoped projection frames and optionally execute with SCFG-default compilers."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .cases import Case
    from .cases.projection import _SLICE_PACK, _SLICE_READ
    from .safety_cfg_cutover import ROOT, check_expectation, invoke, signature
else:
    from cases import Case
    from cases.projection import _SLICE_PACK, _SLICE_READ
    from safety_cfg_cutover import ROOT, check_expectation, invoke, signature


def fixtures():
    # A projected Pack needs one hidden 32-byte owner, independent of slice depth.
    for extra, expected in ((0, "pass"), (1, "err:E117")):
        size = (1 << 30) - 32 + extra
        code = _SLICE_PACK + f"""read() uint uses alloc state:
 pad byte[{size}]
 _=pad[0]
 make(7).s[..][1..3].len
"""
        yield Case(f"slice_frame_{extra}", "temporal", "check", expected, code)
    yield Case("slice_read", "temporal", "run", "pass", _SLICE_READ, check_flags=("--warn-leaks",))
    yield Case("slice_order", "temporal", "run", "pass", _SLICE_PACK + """pair() uses alloc state:
 named=make(1)
 assert(named.s[..].len==4 && trace==0)
 assert(make(2).s[..]==make(3).s[..] && trace==32)
 explicit=make(4)
 explicit.close()
 assert(trace==324)
main() uses alloc state:
 pair()
 assert(trace==3241)
""")


def execute(binary, direct, source):
    # The cutover flag is check-only. Build and run with the caller's default mode.
    def run(*args):
        subprocess.run(args, cwd=source.parent, check=True, timeout=60,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std"), ASAN_OPTIONS="detect_leaks=1", UBSAN_OPTIONS="halt_on_error=1"))

    run(binary, "build", "-t", "c11", "-o", "out.c", source)
    run("clang", "-std=c11", "-O1", "-g", "-fno-omit-frame-pointer", "-fsanitize=address,undefined",
        "out.c", "-lm", "-pthread", "-o", "program")
    run("./program")
    if direct:
        run(binary, "build", "--release", "-t", "x86_64-linux", "-o", "direct", source)
        run("./direct")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    parser.add_argument("--runtime", action="store_true", help="run sanitized C11 and native Linux x64 with the supplied compilers' default builds")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    with tempfile.TemporaryDirectory() as folder:
        for case in fixtures():
            source = Path(folder) / (case.name + ".qq")
            source.write_text(case.code, encoding="utf-8")
            results = []
            for binary in binaries:
                rows, _, status = invoke(binary, case, source, source.parent, ROOT, case.check_flags, 30, True)
                check_expectation(case, rows, status)
                results.append(signature(rows, source.parent))
                if args.runtime and case.kind == "run":
                    execute(binary, binary == binaries[1], source)
            if results[0] != results[1]:
                raise AssertionError((case.name, results))
            print(case.name, "passed")


if __name__ == "__main__":
    main()
