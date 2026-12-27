#!/usr/bin/env python3
"""Check optimized Linux ELF lines, unwind records and live recursive frames."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
# The RISC-V frame pointer points above the saved pair. The others point at it.
FRAMES = {"x86_64-linux": ("rbp", 0), "aarch64-linux": ("x29", 0), "riscv64-linux": ("s0", -2)}
SECTIONS = {".symtab", ".debug_info", ".debug_abbrev", ".debug_line", ".debug_aranges", ".eh_frame", ".eh_frame_hdr"}
# Extra arguments use the caller's stack. The last branch forces a multi-page
# temporary without having to initialize it during the live unwind.
MAIN = """import worker
main() uses io:
 print_u(worker.walk(3,1,2,3,4,5,6,7,8,9))
"""
WORKER = """walk(n,a,b,c,d,e,f,g,h,j uint) uint uses io:
 if n==0:
  assert(args_len()==1)
  print_u(args_len())
  return 7
 x=walk(n-1,a,b,c,d,e,f,g,h,j)
 if n==123: return Pad{}.data[n] as uint
 x*2+n+a+b+c+d+e+f+g+h+j

struct Pad: data byte[12299]
"""
RESULT = "1\n382\n"
COMPACT = "qq trap 0x01 (assert) at worker.qq:3\n"
DETAILED = ("qq trap 0x01 (assert)\n  in walk (worker.qq:3)\n"
            + "  in walk (worker.qq:6)\n" * 3 + "  in main (main.qq:3)\n")


def run(*args, cwd=None, status=0):
    if not __debug__:
        raise SystemExit("ELF debug checks require Python assertions")
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=45)
    assert result.returncode == status, result
    return result


def check_index(exe, headers, frames):
    # Check both relative encodings against independently decoded readelf PCs.
    sections = {name: tuple(int(x, 16) for x in (base, offset, size))
                for name, base, offset, size in re.findall(
                    r"(\.rodata|\.eh_frame(?:_hdr)?)\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\s+00\s+A\s",
                    headers)}
    ro, pos, length = sections[".rodata"]
    start, off, size = sections[".eh_frame"]
    base, p, n = sections[".eh_frame_hdr"]
    assert (ro + length, pos + length) == (start, off) and (start + size, off + size) == (base, p), sections
    hdr = exe.read_bytes()[p:p + n]
    enc, delta, count = struct.unpack_from("<4siI", hdr)
    assert enc == b"\x01\x1b\x03\x3b" and base + 4 + delta == start and n == 12 + 8 * count, hdr
    pairs = [(base + pc, base + fde) for pc, fde in struct.iter_unpack("<ii", hdr[12:])]
    expected = [(int(pc, 16), start + int(pos, 16)) for pos, pc in re.findall(
        r"(?m)^([\da-f]+)\s+[\da-f]+\s+[\da-f]+ FDE .* pc=([\da-f]+)", frames)]
    assert pairs == sorted(expected) and len({pc for pc, _ in pairs}) == count > 0, (pairs, expected)


def inspect(exe, headers):
    funcs = {}
    for line in run("readelf", "-Ws", exe).stdout.splitlines():
        if " FUNC " in line:
            row = line.split()
            funcs[row[-1]] = (int(row[1], 16), int(row[2]))
    frames = run("readelf", "--debug-dump=frames", exe)
    assert not frames.stderr and " CIE" in frames.stdout, frames
    check_index(exe, headers, frames.stdout)
    text = re.search(r"\.text\s+PROGBITS\s+([\da-f]+)\s+[\da-f]+\s+([\da-f]+)\b", headers)
    aranges = run("readelf", "--debug-dump=aranges", exe)
    pairs = re.findall(r"(?m)^\s*([\da-f]{16})\s+([\da-f]{16})\s*$", aranges.stdout)
    assert not aranges.stderr and len(pairs) == 2 and text, aranges
    assert [tuple(int(n, 16) for n in pair) for pair in pairs] == [tuple(int(n, 16) for n in text.groups()), (0, 0)]
    fdes = [(int(lo, 16), int(hi, 16)) for lo, hi in re.findall(r" FDE .* pc=([\da-f]+)\.\.([\da-f]+)", frames.stdout)]
    rows = run("readelf", "--debug-dump=decodedline", exe)
    assert not rows.stderr, rows
    lines = {int(pc, 16): (name, int(line)) for name, line, pc in re.findall(
        r"(?m)^([^\s]+\.qq)\s+(\d+)\s+(0x[\da-f]+)\b", rows.stdout)}
    if shutil.which("llvm-dwarfdump"):
        run("llvm-dwarfdump", "--verify", exe)
    for name, filename, expected in (("worker.walk", "worker.qq", (1, 4, 6)), ("main", "main.qq", (2, 3))):
        start, size = funcs[name]
        assert size and any(lo <= start and start + size <= hi for lo, hi in fdes), (name, funcs, fdes)
        found = {line: pc for pc, (file, line) in lines.items() if file == filename and start <= pc < start + size}
        assert lines.get(start) == (filename, expected[0]) and found.keys() >= set(expected), (name, rows.stdout)
        pcs = [hex(found[i]) for i in expected]
        locations = run("addr2line", "-f", "-e", exe, *pcs).stdout.splitlines()
        assert locations[::2] == [name] * len(expected), locations
        labels = [f"{filename}:{i}" for i in expected]
        assert list(map(os.path.normpath, locations[1::2])) == labels, (pcs, locations)
        if shutil.which("eu-addr2line"):
            other = run("eu-addr2line", "-e", exe, *pcs).stdout.splitlines()
            assert list(map(os.path.normpath, other)) == labels, (pcs, other)
    return funcs


@contextmanager
def debugger(exe, runner, trap=None):
    if not runner:
        yield "gdb", [], "run fail" if trap else "run"
        return
    # Keep the debugger connection local and avoid port collisions across tests.
    endpoint = exe.with_suffix(".sock")
    args = ["fail"] if trap else []
    with subprocess.Popen([*runner, "-g", endpoint.name, exe, *args], cwd=exe.parent, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as process:
        try:
            deadline = time.monotonic() + 5
            while not endpoint.is_socket():
                if process.poll() is not None:
                    raise RuntimeError(process.stderr.read())
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"QEMU did not open {endpoint}")
                time.sleep(0.01)
            yield "gdb-multiarch", [f"target remote ./{endpoint.name}"], "continue"
            out, err = process.communicate(timeout=5)
            expected = (1, "", trap) if trap else (0, RESULT, "")
            assert (process.returncode, out, err) == expected, (process.returncode, out, err)
        finally:
            if process.poll() is None:
                process.kill()
            endpoint.unlink(missing_ok=True)


def unwind(exe, target, runner, funcs):
    # Both the debugger and an independent walk through the saved frame pointers
    # must find three recursive callers followed by main.
    reg, index = FRAMES[target]
    with debugger(exe, runner) as (gdb, setup, start):
        # A frame pointer alone cannot identify the caller before setup.
        entry = funcs["worker.walk"][0]
        commands = [*setup, f"break *{entry:#x}", "ignore 1 3", "break worker.qq:4", start, "bt 5",
                    "continue", "bt 5", f"set $chain=(unsigned long *)${reg}"]
        for _ in range(4):
            commands.extend([f'printf "saved=%lx\\n", $chain[{index + 1}]',
                             f"set $chain=(unsigned long *)$chain[{index}]"])
        commands.append("continue")
        result = run(gdb, "-nx", "-batch", "-iex", "set auto-load off", exe,
                     *(item for command in commands for item in ("-ex", command)), cwd=exe.parent)
    frames = re.findall(r"(?m)^#\d+\s+.*$", result.stdout)
    saved = [int(pc, 16) for pc in re.findall(r"saved=([\da-f]+)", result.stdout)]
    assert len(frames) == 10 and len(saved) == 4, result
    for start, line in ((0, 1), (5, 4)):
        assert "worker.walk" in frames[start] and f"worker.qq:{line}" in frames[start], result
        for i, pc in enumerate(saved, 1):
            name, site = ("worker.walk", "worker.qq:6") if i < 4 else ("main", "main.qq:3")
            lo, size = funcs[name]
            frame = frames[start + i]
            assert name in frame and site in frame and lo < pc <= lo + size, (result, funcs)


def check_cold_frame(exe, funcs, runner, use_gdb, trap):
    # walk ends with a cold call after the stack adjustment thunks. Its
    # saved return address and all callee-saved registers still belong to the body.
    start, size = funcs["worker.walk"]
    call = start + size - 4
    if use_gdb:
        with debugger(exe, runner, trap) as (gdb, setup, begin):
            cmds = [*setup, f"break *{call:#x}", begin, "bt 5", "continue"]
            bt = run(gdb, "-nx", "-batch", "-iex", "set auto-load off", exe,
                     *(arg for cmd in cmds for arg in ("-ex", cmd)), cwd=exe.parent)
        frames = re.findall(r"(?m)^#\d+\s+.*$", bt.stdout)
        assert len(frames) == 5 and "worker.walk" in frames[0] and "main.qq:3" in frames[4], bt
        assert all("worker.qq:6" in frame for frame in frames[1:4]), bt
    table = run("readelf", "--debug-dump=frames-interp", exe).stdout
    rows = [r[1:] for r in map(str.split, table.splitlines())
            if r and re.fullmatch(r"[0-9a-f]{16}", r[0]) and start <= int(r[0], 16) <= call]
    body = max(rows, key=lambda row: sum(field.startswith("c-") for field in row))
    assert body[-1].startswith("c-") and rows[-1] == body, rows


def check_dead_tail(qq, root):
    # An eliminated return and the next function can share an output PC.
    src = root / "tail.qq"
    src.write_text("""first(x uint) uint:
 return x+2
 return x+99
second(x uint) uint:
 return x+3
main() uses io:
 print_u(second(first(args_len())))
""")
    exe = root / "tail"
    for opts in (["--profile"], ["-g"], ["--release", "-g"]):
        run(qq, "build", *opts, "-t", "x86_64-linux", "--verify-output", "-o", exe, src)
        sym = next(s for s in run("readelf", "-Ws", exe).stdout.splitlines() if s.endswith(" second"))
        loc = run("addr2line", "-s", "-e", exe, sym.split()[1]).stdout.strip()
        assert loc == "tail.qq:4", (opts, loc)


def check(qq, src, target, remote):
    runner = direct_runner(target, ROOT)
    use_gdb = shutil.which("gdb") if runner == () else remote and runner and "qemu" in runner[0]
    for mode, opts, trap in (
        ("plain", ["--release"], COMPACT),
        ("profile", ["--profile"], COMPACT),
        ("debug", ["--release", "-g"], DETAILED),
        ("stripped", ["--profile", "--strip-traps"], "qq trap 0x01\n"),
        ("stripped-debug", ["--release", "-g", "--strip-traps"], "qq trap 0x01\n"),
    ):
        exe = src.parent / f"{target}-{mode}"
        receipt = exe.with_suffix(".json")
        # Keep basename checks independent of whether TMPDIR is under the checkout.
        run(qq, "build", "-t", target, *opts, "--verify-output", "--receipt", receipt, "-o", exe, src, cwd=src.parent)
        info = json.loads(receipt.read_text())
        assert info["target"] == target and info["backend_verified"] and info["release"], info
        assert bytes(src.parent) not in exe.read_bytes(), exe
        headers = run("readelf", "-WS", exe).stdout
        sections = set(headers.split()) & SECTIONS
        assert sections == (set() if mode == "plain" else SECTIONS), (exe, sections)
        if runner is not None:
            ok = run(*runner, exe)
            assert (ok.stdout, ok.stderr) == (RESULT, ""), ok
            fail = run(*runner, exe, "fail", status=1)
            assert (fail.stdout, fail.stderr) == ("", trap), fail
        if mode == "plain":
            continue
        funcs = inspect(exe, headers)
        if use_gdb and mode in ("profile", "debug"):
            unwind(exe, target, runner, funcs)
        if target == "aarch64-linux":
            check_cold_frame(exe, funcs, runner, use_gdb, trap)
    method = "native" if runner == () else " ".join(runner) if runner else "build only"
    print("PASS", target, "optimized ELF lines and unwind records,", method, "with GDB" if use_gdb else "")


def check_source_directory(qq, root):
    # A basename can identify neither the module nor the source file in GDB.
    src = root / "src"
    for module, term in (("first", "n"), ("second", "2*n")):
        path = src / module / "worker.qq"
        path.parent.mkdir(parents=True)
        path.write_text(f"walk(n uint) uint:\n if n==0: return 0\n walk(n-1)+{term}\n")
    entry = src / "main.qq"
    entry.write_text("""import first/worker as left
import second/worker as right
main() uses io:
 print_u(left.walk(args_len()))
 print_u(right.walk(args_len()))
""")
    external = root / "external"
    external.mkdir()
    names = ("worker.walk", "second_worker.walk")
    cases = (
        ("relative", ["src/main.qq"], root, root, names),
        ("absolute", [entry], root, root, names),
        ("mixed", [entry, "src/second/worker.qq"], root, root, ("first_worker.walk", "worker.walk")),
        ("external", [entry], external, src, names),
        ("external-mixed", [entry, "../src/second/worker.qq"], external, external,
         ("first_worker.walk", "worker.walk")),
    )
    for target in FRAMES:
        for mode, inputs, cwd, source_dir, symbols in cases:
            if mode != "absolute" and target != "x86_64-linux":
                continue
            exe = root / f"{target}-{mode}-paths"
            run(qq, "build", "--profile", "-t", target, "--verify-output", "-o", exe, *inputs, cwd=cwd)
            assert os.fsencode(root) not in exe.read_bytes()
            rows = run("readelf", "-Ws", exe).stdout.splitlines()
            pcs = [next(row.split()[1] for row in rows if row.endswith(f" {name}")) for name in symbols]
            paths = (src / f"{module}/worker.qq" for module in ("first", "second"))
            labels = [f"{os.path.relpath(path, source_dir)}:1" for path in paths]
            for tool in ("addr2line", "eu-addr2line"):
                if tool == "addr2line" or shutil.which(tool):
                    lookup = run(tool, "-e", exe, *pcs, cwd=source_dir).stdout.splitlines()
                    assert list(map(os.path.normpath, lookup)) == labels, (target, mode, tool, lookup)
            if target == "x86_64-linux" and shutil.which("gdb"):
                shown = run("gdb", "-nx", "-batch", "-iex", "set auto-load off", exe,
                            "-ex", f"list *0x{pcs[0]}", "-ex", f"list *0x{pcs[1]}", cwd=source_dir)
                assert all(term in shown.stdout for term in ("walk(n-1)+n", "walk(n-1)+2*n")), (mode, shown)
    assert (root / "x86_64-linux-relative-paths").read_bytes() == (root / "x86_64-linux-absolute-paths").read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qemu-gdb", action="store_true", help="also unwind emulated targets with gdb-multiarch")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C", DEBUGINFOD_URLS="")
    with tempfile.TemporaryDirectory(prefix="qq_profile_") as work:
        src = Path(work) / "main.qq"
        src.write_text(MAIN)
        src.with_name("worker.qq").write_text(WORKER)
        rejected = src.parent / "rejected"
        bad = run(args.qq, "build", "--mir", "--profile", "-t", "x86_64-linux", "-o", rejected, src, status=2)
        assert "--profile" in bad.stderr and "--mir" in bad.stderr and not rejected.exists(), bad
        check_dead_tail(args.qq.resolve(), src.parent)
        check_source_directory(args.qq.resolve(), src.parent)
        for target in FRAMES:
            check(args.qq.resolve(), src, target, args.qemu_gdb)


if __name__ == "__main__":
    main()
