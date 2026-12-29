#!/usr/bin/env python3
"""Compare split C11 builds after a private edit and a shared declaration change."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_c11_inline_inputs import fixture, widen
from test_mod_cache_bundle import ROOT, require, same_stamp_edit, supported


def exercise(qq, base):
    project = base / "project"
    project.mkdir()
    entry, step = fixture(project)
    step.write_text("struct Shape: val uint,extra byte\nbase(x uint) uint:\n s=Shape{val=x}\n s.val+1\n"
                    "pub bump(x uint) uint: base(x)+3\n")
    cache = base / "cache"
    output = base / "app"
    settings = dict(QQ_STD=str(ROOT / "std"), PATH="/usr/bin:/bin", LC_ALL="C", QQ_CLANG_JOBS="2",
                    HOME=str(base), TMPDIR=str(base), QQ_CACHE_DIR=str(cache))

    def build(expected, opt="-O1", compiler=qq, stdout=b"", **options):
        command = [compiler, "build", "--release", "-t", "native", opt, "-o", output, entry]
        p = subprocess.run(command, cwd=project, env={**settings, **options}, capture_output=True, timeout=90)
        require(not p.returncode and not p.stderr and not p.stdout, p)
        app = subprocess.run([output], timeout=5, capture_output=True)
        require((app.returncode, app.stdout, app.stderr) == (expected, stdout, b""), app)
        return output.read_bytes()

    def records():
        return {p: p.stat().st_mtime_ns for p in cache.rglob("*.gco")}

    def changed(before):
        now = records()
        require(before.keys() <= now.keys(), "a build removed an unrelated record")
        return sum(before.get(p) != stamp for p, stamp in now.items())

    original = build(181, QQ_NO_CACHE="1")
    require(not records(), "disabled cache published generated objects")
    require(build(181) == original, "initial cache fill changed the linked image")
    n = len(records())
    require(n > 1, "split build did not cache generated objects")
    for p in records():
        require(p.read_bytes().startswith(b"\x7fELF") and p.stat().st_mode & 0o777 == 0o600, p)
        os.utime(p, ns=(0, 0))
    initial = records()
    other = base / "other stage"
    other.mkdir()
    require(build(181, TMPDIR=str(other)) == original and records() == initial, "a new stage lost warm objects")

    first, second = list(initial)[:2]
    wanted = first.read_bytes()
    first.write_bytes(second.read_bytes())
    require(build(181) == original and first.read_bytes() == wanted, "used another unit's object")
    first.write_bytes(wanted[:-1])
    require(build(181) == original and first.read_bytes() == wanted, "accepted a truncated record")

    warm = records()
    same_stamp_edit(step, b"val+1", b"val+2")
    edited = build(182)
    require(edited != original and changed(warm) == 1, "a private helper edit should replace one compiled unit")
    warm = records()
    require(edited == build(182, QQ_NO_CACHE="1") and records() == warm, "private edit differed from fresh")
    same_stamp_edit(step, b"val+2", b"val+1")
    require(build(181) == original and records() == warm, "reverting a private edit lost the original records")

    part = project / "group_03.qq"
    original_body = part.read_bytes()
    widen(project)
    wider = build(6)
    require(changed(warm) == 1, "a wider edit rebuilt other modules")
    warm = records()
    require(wider == build(6, QQ_NO_CACHE="1") and records() == warm, "wider edit differed from fresh")
    part.write_bytes(original_body)
    require(build(181) == original and records() == warm, "failed to recover the original module")

    # The struct is emitted only in the common header. All unit bodies stay byte-identical.
    same_stamp_edit(step, b"extra byte", b"extra uint")
    shared = build(181)
    require(changed(warm) == n, "a new shared declaration did not invalidate every unit")
    warm = records()
    require(build(181, QQ_NO_CACHE="1") == shared and records() == warm, "header change differed from fresh")
    other_opt = build(181, "-O3")
    require(changed(warm) == n, "different optimization flags shared generated objects")
    warm = records()
    require(build(181, "-O3", QQ_NO_CACHE="1") == other_opt and records() == warm, "optimized output differed")

    copy = base / "compiler"
    shutil.copyfile(qq, copy)
    with copy.open("ab") as file:
        file.write(b"changed compiler image")
    copy.chmod(0o700)
    require(build(181, compiler=copy) == shared and changed(warm) == n, "a new compiler reused old objects")
    warm = records()
    tools = base / "tools"
    tools.mkdir()
    wrapper = tools / "clang"
    log = base / "runs"
    wrapper.write_text('#!/bin/sh\nprintf "run\\n" >> "$RUNS"\nexec /usr/bin/clang "$@"\n')
    wrapper.chmod(0o700)
    require(build(181, PATH=f"{tools}:/usr/bin:/bin", RUNS=str(log)) == shared, "wrapped compiler output differed")
    require(len(log.read_text().splitlines()) == n + 1 and records() == warm, "skipped a wrapped driver command")
    # Printing enables a signal handler that pulls in a system header.
    entry.write_text(entry.read_text().replace(" v=args_len()", " print_u(42)\n v=args_len()"))
    printed = build(181, stdout=b"42\n", QQ_NO_CACHE="1")
    require(build(181, stdout=b"42\n") == printed, "system header fallback changed the executable")
    require(records() == warm, "published a generated object that used a system header")
    print(f"PASS {n} split objects, one private edit, shared declarations, flags, compiler and driver changes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not supported():
        print("SKIP generated objects require a supported x86-64 Linux host and system Clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq-generated-") as folder:
        exercise(args.qq.resolve(), Path(folder).resolve())


if __name__ == "__main__":
    main()
