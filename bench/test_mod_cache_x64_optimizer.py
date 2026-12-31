#!/usr/bin/env python3
"""Compare local x86-64 optimizer replay with fresh native emission."""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile

from test_mod_cache_build import ROOT, change, require


ENTRY = """import early
import core
main() uint uses io:
 n=os.argc()
 if n>1: return core.trap(n)
 early.first(n)+core.keep(n)
"""
EARLY = """first(n uint) uint:
 a=n
 for i..n: a+=i+1
 a
"""
CORE = """import targets
keep(n uint) uint:
 a=targets.left(n)
 for i..n: a+=(i+4)
 a
trap(n uint) uint:
 if n==2: assert(false)
 n
"""
TARGETS = """left(n uint) uint:
 a=n
 for i..n: a+=(i+3)*(n+1)
 a
right(n uint) uint:
 a=n
 for i..n: a+=(i+5)*(n+1)
 a
"""


def requests(path):
    data = path.read_bytes()
    require(len(data) > 32, path)
    end, pos, shapes = len(data) - 32, 0, set()
    while pos < end:
        request = data[pos:pos + 32]
        size, code, _, fixes = struct.unpack_from("<4I", data, pos + 32)
        require(size == 12 + code + 8 * fixes, (pos, size, code, fixes))
        shapes.add(request)
        pos += 36 + size
    require(pos == end and shapes, (pos, end, path))
    return shapes


def exercise(qq, root):
    out, cache = root / "app", root / "cache"
    core, early = root / "core.qq", root / "early.qq"
    for name, body in (("main.qq", ENTRY), ("targets.qq", TARGETS), (core.name, CORE), (early.name, EARLY)):
        change(root / name, body)
    settings = {"PATH": "", "HOME": str(root), "TMPDIR": str(root), "QQ_STD": str(ROOT / "std"),
                "QQ_CACHE_DIR": str(cache)}

    def call(args, options):
        return subprocess.run(args, cwd=root, env=options, capture_output=True, timeout=30)

    def build(reuse, *flags, compiler=qq):
        options = dict(settings, QQ_NO_CACHE="0" if reuse else "1")
        result = call([compiler, "build", "--release", "-t", "x86_64-linux",
                       *flags, "-o", out, "main.qq"], options)
        require(result.returncode == 0, result)
        ordinary, trap = call([out], options), call([out, "trap"], options)
        return out.read_bytes(), ordinary.returncode, trap.returncode, trap.stderr

    def compare(code, line, *flags, compiler=qq):
        cached, fresh = build(True, *flags, compiler=compiler), build(False, *flags, compiler=compiler)
        require(cached == fresh, "replay differs from fresh native emission")
        require(cached[1:3] == (code, 1) and f"(assert) at core.qq:{line}".encode() in cached[3], cached[1:])
        return hashlib.sha256(cached[0]).hexdigest()

    def banks():
        return sorted(cache.rglob("*.x64opt"))

    def stamp(path):
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns

    original = compare(13, 7)
    require(len(banks()) == 1, f"expected an optimizer bank, found {banks()}")
    bank = banks()[0]
    seed = requests(bank)
    other = root / "cold-cache"
    settings["QQ_CACHE_DIR"] = str(other)
    require(compare(13, 7) == original, "independent cold build changed the output")
    settings["QQ_CACHE_DIR"] = str(cache)
    copies = list(other.rglob("*.x64opt"))
    require(len(copies) == 1 and copies[0].read_bytes() == bank.read_bytes(),
            "cold optimizer banks were not deterministic")
    os.utime(bank, ns=(0, 0))
    first = stamp(bank)
    require(compare(13, 7) == original and first == stamp(bank), "stable build rewrote its optimizer bank")

    # Moving the trap changes its current operand without changing its optimizer request.
    moved_trap = CORE.replace(" if n==2:", "\n if n==2:")
    change(core, moved_trap)
    require(compare(13, 8) != original and stamp(bank) == first, "moving a trap replaced its optimizer bank")

    # The same call instructions must pick up the new callee.
    change(core, moved_trap.replace("targets.left(n)", "targets.right(n)"))
    relocated = compare(17, 8)
    newer = requests(bank)
    require(seed < newer, "the current target did not add a record alongside the original requests")

    change(early, EARLY.replace("a+=i+1", "a+=(i+2)*(n+3)"))
    moved = compare(24, 8)
    require(relocated != moved and newer < requests(bank), "the body edit did not add a new request")
    os.utime(bank, ns=(0, 0))
    edited = stamp(bank)
    require(compare(24, 8, "--verify-output") == moved and stamp(bank) == edited,
            "verified route changed the optimizer bank")

    data = bank.read_bytes()
    bank.write_bytes(data[:40] + bytes([data[40] ^ 1]) + data[41:])
    os.utime(bank, ns=(0, 0))
    require(compare(24, 8) == moved and stamp(bank) != edited and seed - requests(bank),
            "the damaged bank was not rebuilt from current requests")

    # The executable format permits a trailer. It changes the running image hash
    # without altering the compiler's code or the program produced by the test.
    modified = root / "qq-with-trailer"
    shutil.copy2(qq, modified)
    with modified.open("ab") as file:
        file.write(b"\noptimizer record identity control\n")
    before = stamp(bank)
    require(compare(24, 8, compiler=modified) == moved and len(banks()) == 2 and stamp(bank) == before,
            "a different compiler image used the original optimizer bank")
    print("optimizer replay agrees with fresh x86-64 output across relocation, edits and record repair")


def edited_parts(qq, root):
    from test_mod_cache_x64 import BuildTrial, baseline, compare

    trial = BuildTrial(root, qq)
    helpers = "".join(f"step{i}(x uint) uint: x+side.delta()+{i}\n" for i in range(64))
    calls = "".join(f" x=step{i}(x)\n" for i in range(64))
    # The child runtime stubs are always emitted fresh. Ordinary rows must still replay.
    change(trial.main, "import core\nimport side\nimport std/_child_proc as child\n"
           "lookup() uint:\n a uint[2]=[7,13]\n 1/(3-core.offset())+a[core.offset()]\n"
           'check() uint uses io alloc:\n p,input,out,err=child.start("",[""]) !_ {return steps()}\n'
           " input.close()\n out.close()\n err.close()\n p.close()\n 255\n"
           "steps() uint:\n x=0\n"
           + calls + " lookup()+x%256\n" + helpers)
    side = root / "side.qq"
    change(side, "delta() uint: 0\n")
    change(trial.core, "offset() uint: 0\n")
    record, before = baseline(trial)
    bank, = trial.cache.rglob("*.x64opt")
    # Without the bank, falling back to the optimizer for any body would republish it.
    saved = bank.read_bytes()
    bank.unlink()
    require(trial.build(True) == before and not bank.exists(), "incomplete replay across child stubs")
    bank.write_bytes(saved)
    seed = requests(bank)
    os.utime(bank, ns=(0, 0))
    change(trial.core, "offset() uint: 1\n")
    after = compare(trial, record, before)
    require(bank.stat().st_mtime_ns == 0 and requests(bank) == seed, "a native edit rewrote the optimizer bank")
    # A changed bounds check only invalidates the reader and its callers.
    change(trial.core, "offset() uint: 2\n")
    trap = compare(trial, record, after)
    require(trap[2][2] == b"qq trap 0x05 (bounds) at main.qq:6\n", trap[2])
    require(bank.stat().st_mtime_ns == 0 and requests(bank) == seed, "a bounds edit rewrote the optimizer bank")
    # A division check can change alongside the bounds check.
    change(trial.core, "offset() uint: 3\n")
    zero = compare(trial, record, trap)
    require(zero[2][2] == b"qq trap 0x10 (div0) at main.qq:6\n", zero[2])
    require(bank.stat().st_mtime_ns == 0 and requests(bank) == seed, "a division edit rewrote the optimizer bank")
    # An unchanged proof can still leave many new optimizer requests.
    change(trial.core, "offset() uint: 0\n")
    change(side, "delta() uint: 1\n")
    many = compare(trial, record, zero)
    require(seed < requests(bank), "a large edit did not update the optimizer bank")
    bank.unlink()
    change(side, "delta() uint: 2\n")
    compare(trial, record, many)
    require(requests(bank) - seed, "a native edit did not restore the missing optimizer bank")


def check_interpreted(qq, root):
    source, output, cache = root / "guest.qq", root / "interpreted", root / "guest-cache"
    change(source, "main() uint: 7\n")
    settings = {"PATH": "", "HOME": str(root), "TMPDIR": str(root), "QQ_STD": str(ROOT / "std"),
                "QQ_CACHE_DIR": str(cache), "QQ_NO_CACHE": "0"}
    args = ["build", "--release", "-t", "x86_64-linux", "-o", output, source]
    selfhost = ROOT / "selfhost/src/main.qq"
    # Match the guest's argv[0]. The host and guest still run different commands.
    result = subprocess.run([selfhost, "run", "--release", "-t", "interp", selfhost, "--", *args],
                            executable=qq, cwd=root, env=settings, capture_output=True, timeout=75)
    require(result.returncode == 0, result)
    records = sorted(path.name for path in cache.rglob("*") if path.is_file())
    require(not records, f"interpreted compiler wrote persistent records: {records}")
    from_guest = output.read_bytes()
    settings["QQ_NO_CACHE"] = "1"
    fresh = subprocess.run([qq, *args], cwd=root, env=settings, capture_output=True, timeout=30)
    require(fresh.returncode == 0 and output.read_bytes() == from_guest, fresh)
    ran = subprocess.run([output], cwd=root, env=settings, timeout=30)
    require(ran.returncode == 7, ran)
    print("interpreted compiler output agrees with a fresh build and leaves the host cache untouched")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64":
        print("skipping optimizer replay on this host")
        return
    with tempfile.TemporaryDirectory(prefix="qq-x64-opt-") as temp:
        root = Path(temp).resolve()
        exercise(args.qq, root)
        check_interpreted(args.qq, root)
    with tempfile.TemporaryDirectory(prefix="qq-x64-parts-") as temp:
        edited_parts(args.qq, Path(temp).resolve())


if __name__ == "__main__":
    main()
