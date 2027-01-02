"""Verify RV64 path-helper unwind rows through the return and overflow jump."""

import argparse
import os
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner
from test_profile_elf import ROOT, check_index, run


def check_rv64_path_rows(name, start, stop, lines):
    if name == "__qq_rt$path_copy":
        if any(line.strip() for line in lines):
            raise AssertionError((name, lines))
        return
    tail = name == "__qq_rt$path_cstr"
    regs = ("ra", "s1", "s2", "s3") if tail else ("ra", "s1")
    if not lines or lines[0].split() != ["LOC", "CFA", *regs]:
        raise AssertionError((name, lines))
    rows = []
    for line in lines[1:]:
        pc, *rules = line.split()
        state = tuple(rules)
        if not rows or rows[-1][1] != state:
            rows.append((int(pc, 16), state))

    initial = ("s",) + ("u",) * (len(regs) - 1)
    saved = tuple(f"c-{8 * n}" for n in range(1, len(regs) + 1))
    bare = ("sp+0", *initial)
    expected = [(start, bare)]
    base = "sp+32" if tail else "sp+16"
    for n in range(len(regs) + 1):
        expected.append((start + 4 * (n + 1), (base, *saved[:n], *initial[n:])))
    ret = stop - (8 if tail else 4)
    if not tail:
        # Two probe instructions, then load the page size and adjust SP.
        expected.append((start + 28, ("sp+4112", *saved)))
        expected.append((ret - 12, (base, *saved)))
    for n in reversed(range(len(regs))):
        expected.append((ret - 4 * (n + 1), (base, *saved[:n], *initial[n:])))
    expected.append((ret, bare))
    if tail:
        # The overflow guard bypasses the epilogue and jumps with the full frame live.
        expected.append((ret + 4, ("sp+32", *saved)))
    if rows != expected:
        raise AssertionError((name, rows, expected))


def inspect_rv64_path_runtime(exe):
    suffixes = ("path_copy", "path_cstr", "file_exists", "remove_file", "rmdir", "mkdir")
    names = {f"__qq_rt${suffix}" for suffix in suffixes}
    symbols = {}
    for line in run("readelf", "-Ws", exe).stdout.splitlines():
        row = line.split()
        if len(row) >= 8 and row[3] == "FUNC" and row[-1] in names:
            name = row[-1]
            start = int(row[1], 16)
            size = int(row[2])
            if name in symbols or size <= 0:
                raise AssertionError(row)
            symbols[name] = (start, start + size)
    if symbols.keys() != names:
        raise AssertionError(sorted(names - symbols.keys()))

    frames = run("readelf", "--debug-dump=frames-interp", exe)
    if frames.stderr:
        raise AssertionError(frames)
    check_index(exe, run("readelf", "-SW", exe).stdout, frames.stdout)
    fdes = [(int(lo, 16), int(hi, 16), body.splitlines()) for lo, hi, body in re.findall(
        r" FDE [^\n]* pc=([0-9a-f]+)\.\.([0-9a-f]+)\n((?:[^\n]+\n)*)", frames.stdout)]
    for name, (start, stop) in symbols.items():
        overlap = [(lo, hi, rows) for lo, hi, rows in fdes if lo < stop and start < hi]
        if len(overlap) != 1 or overlap[0][:2] != (start, stop):
            raise AssertionError((name, start, stop, overlap))
        check_rv64_path_rows(name, start, stop, overlap[0][2])


def check_rv64_path_runtime(qq, directory):
    source = directory / "runtime-paths.qq"
    source.write_text("""main() int uses io:
 dir=arg(1)
 file=arg(2)
 if sys_rename(file,file)!=0: return 6
 if mkdir(dir)!=0: return 1
 if !file_exists(dir): return 2
 if remove_file(file)!=0: return 3
 if sys_rmdir(dir)!=0: return 4
 if file_exists(file)||file_exists(dir): return 5
 0
""")
    target = "riscv64-linux"
    exe = directory / "runtime-paths"
    run(qq, "build", "--verify-output", "-t", target, "--profile", "-o", exe, source)
    debug = exe.with_name("runtime-paths-debug")
    run(qq, "build", "--verify-output", "-t", target, "--release", "-g", "-o", debug, source)
    if exe.read_bytes() != debug.read_bytes():
        raise AssertionError("RV64 profile and release debug binaries differ")
    inspect_rv64_path_runtime(exe)
    runner = direct_runner(target, ROOT)
    if runner is not None:
        folder, file = directory / "runtime-dir", directory / "runtime-file"
        file.touch()
        result = run(*runner, exe, folder, file)
        if result.stderr or file.exists() or folder.exists():
            raise AssertionError(result)
    print("PASS", target, "path copy leaf and five framed path runtime unwind ranges")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    os.environ["LC_ALL"] = "C"
    with tempfile.TemporaryDirectory(prefix="qq_rv64_path_unwind_") as work:
        check_rv64_path_runtime(args.qq.resolve(), Path(work))


if __name__ == "__main__":
    main()
