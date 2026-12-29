#!/usr/bin/env python3
"""Check byte line offsets across C11 release trap runs."""

import argparse
from collections import Counter
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from c11_trap_sites import check_invalid_table, check_reason_counts

ROOT = Path(__file__).resolve().parents[1]
RUNS = rb"static const uint(32|64)_t qq_runs\[\]=\{\n([0-9UL,\n]+)\};"
SITES = rb"static const uint8_t qq_sites\[\]=\{\n([0-9U,\n]+)\};"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def run(*args, check=True):
    result = subprocess.run(args, capture_output=True, timeout=45)
    if check:
        require(result.returncode == 0, (args, result))
    return result


def fixture(folder, first, clustered):
    src = folder / "main.qq"
    src.with_name("helper.qq").write_text("read(s str,i uint) uint:\n s[i] as uint\n")
    lines = [
        "import helper",
        "main() uses io panic:",
        " n=args_len()",
        ' if n<=260: print_u(read("x",n-1,if n==1: 2 else: n))',
        ' elif n==261: print_u(helper.read("x",1))',
        " else: assert(n==1)",
        "read(s str,i,n uint) uint:",
    ]
    cases = {261: (5, "bounds", "helper.qq", 2), 262: (1, "assert", "main.qq", 6)}
    for n in range(2, 261):
        if n == 2:
            line = first
        elif not clustered:
            line = first + 256 * (n - 2)
        elif n >= 202:
            line = first + 255 + (n - 202)
        else:
            line = first + (n - 2)
        lines.extend([""] * (line - len(lines) - 1))
        lines.append(f" if n=={n}: return s[i] as uint")
        cases[n] = (5, "bounds", "main.qq", line)
    src.write_text("\n".join([*lines, " 0", ""]))
    return src, cases


def check(qq, cc, folder, first, run_width):
    folder.mkdir()
    src, cases = fixture(folder, first, run_width != 0)
    c, exe = src.with_suffix(".c"), src.with_name("probe")
    cmd = (qq, "build", "--release", "-t", "c11", "-o", c, src)
    run(*cmd)
    data = c.read_bytes()
    check_reason_counts(data, Counter(code for code, _, _, _ in cases.values()))
    runs, sites = re.search(RUNS, data), re.search(SITES, data)
    if run_width:
        require(runs and int(runs[1]) == run_width and sites, f"expected {run_width}-bit runs and byte line offsets")
        # Missing runs must never turn line offsets into packed reasons.
        check_invalid_table(data, b"row=(uint32_t)qq_runs[lo];", b"row=0*qq_runs[lo];")
        check_invalid_table(data, runs[0], b"")
        check_invalid_table(data, runs[0], runs[0].replace(runs[2], b""))
        check_invalid_table(data, runs[0], re.sub(rb"U(?:LL)?,", b"ULUL,", runs[0], count=1))
        check_invalid_table(data, sites[0], sites[0].replace(b"255U,", b"-1U,", 1))
        check_invalid_table(data, sites[0], sites[0][:-2])
        require(b"255U,\n" in sites[1], "255 must fit in the first line run")
        if run_width == 64:
            require(max(map(int, re.findall(rb"(\d+)ULL,", runs[2]))) > 0xffffffff, "run starts must use high bits")
    else:
        require(not sites, "single-site runs must keep the full line numbers")
    for compiler in cc:
        run(compiler, "-std=c11", "-O2", "-pedantic-errors", c, "-o", exe)
        ok = run(exe)
        require((ok.stdout, ok.stderr) == (b"120\n", b""), ok)
        for n in (2, 201, 202, 203, 260, 261, 262):
            code, reason, file, line = cases[n]
            failed = run(exe, *(["x"] * (n - 1)), check=False)
            expected = f"qq trap 0x{code:02x} ({reason}) at {file}:{line}\n".encode()
            require((failed.returncode, failed.stdout, failed.stderr) == (1, b"", expected), (n, expected, failed))
    if run_width == 32:
        run(*cmd, "--strip-traps")
        data = c.read_bytes()
        require(b" qq_runs[]=" not in data and b" qq_sites[]=" not in data, "stripped C contains trap rows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    cc = [name for name in ("gcc", "clang") if shutil.which(name)] or ["cc"]
    with tempfile.TemporaryDirectory(prefix="qq_trap_lines_") as tmp:
        folder = Path(tmp)
        check(args.qq.resolve(), cc, folder / "near", 300, 32)
        check(args.qq.resolve(), cc, folder / "far", 70000, 64)
        check(args.qq.resolve(), cc, folder / "sparse", 300, 0)
    print(f"PASS C11 trap line offsets, run boundaries, fallback and stripping ({', '.join(cc)})")


if __name__ == "__main__":
    main()
