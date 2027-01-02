#!/usr/bin/env python3
"""Compare split C11 builds after a private edit and a shared declaration change."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_c11_inline_inputs import fixture, widen
from test_mod_cache_bundle import BUNDLE, MANIFEST, ROOT, check_home, require, same_stamp_edit, supported


def exercise(qq, base):
    root = base / "project"
    project = root / "src"
    project.mkdir(parents=True)
    entry, step = fixture(project)
    # The helper can inline locally. Its callback needs one address across the split.
    step.write_text("""struct Shape: val uint,extra byte
base(x uint) uint:
 s=Shape{val=x}
 s.val+1
offset(x uint,enabled bool) uint: if enabled: x+3 else: x
apply(f fn(uint,bool) uint,x uint) uint: f(x,x!=0)
pub bump(x uint) uint: apply(offset,base(x))
""")
    # The executable must see the original bytes, including digits immediately after escaped characters.
    label = r'__FILE__7###7%:/*asmQQ_SYM_Pragma__has_include__DATE____builtin_popcountll\u1234\U00000035??/"'
    step.write_text(step.read_text() + f"pub label() str: {json.dumps(label)}\n")
    probe = " if args_len()>1: return if arg(1)==step.label(): 0 else: 1\n"
    entry.write_text(entry.read_text().replace(" v=args_len()", probe + " v=args_len()"))
    cache = base / "cache"
    output = base / "app"
    settings = dict(QQ_STD=str(ROOT / "std"), PATH="/usr/bin:/bin", LC_ALL="C", QQ_CLANG_JOBS="2",
                    HOME=str(base), TMPDIR=str(base), QQ_CACHE_DIR=str(cache))

    def build(expected, opt="-O1", compiler=qq, stdout=b"", cpu="", **options):
        command = [compiler, "build", "--release", "-t", "native", opt, "-o", output, entry]
        if cpu:
            command.append(f"--cpu={cpu}")
        p = subprocess.run(command, cwd=project, env={**settings, **options}, capture_output=True, timeout=90)
        require(not p.returncode and not p.stderr and not p.stdout, p)
        app = subprocess.run([output], timeout=5, capture_output=True)
        require((app.returncode, app.stdout, app.stderr) == (expected, stdout, b""), app)
        return output.read_bytes()

    def records(kind="gco"):
        return {p: p.stat().st_mtime_ns for p in cache.rglob(f"*.{kind}")}

    def changed(before, kind="gco"):
        now = records(kind)
        require(before.keys() <= now.keys(), "a build removed an unrelated record")
        return sum(before.get(p) != stamp for p, stamp in now.items())

    original = build(181, QQ_NO_CACHE="1")
    require(not records(), "disabled cache published generated objects")
    host = build(181, cpu="host")
    require(not records("cplan") and not records(), "host CPU selection probed the object cache")
    require(host == build(181, cpu="native", QQ_NO_CACHE="1"), "host CPU output differed from a fresh build")
    require(build(181, QQ_CLANG_JOBS="1") == original, "single-worker fill changed the linked image")
    n = len(records())
    require(n > 1, "function values and strings must allow caching split objects")
    for p in records():
        require(p.read_bytes().startswith(b"\x7fELF") and p.stat().st_mode & 0o777 == 0o600, p)
        os.utime(p, ns=(0, 0))
    initial = records()
    require(build(181, TZ="UTC+09") == original and records() == initial,
            "time zone formatting in file metadata changed the object identity")
    for arg, status in ((label, 0), (label.replace("###", "##!"), 1)):
        require(subprocess.run([output, arg], timeout=5).returncode == status, "string bytes changed")
    plan, = cache.rglob("*.cplan")
    proof = plan.read_bytes()
    plan.write_bytes(proof[:-1] + bytes([proof[-1] ^ 1]))
    require(build(181) == original and plan.read_bytes() == proof and records() == initial,
            "a damaged driver record escaped verification or displaced a generated object")
    other = base / "other stage"
    other.mkdir()
    require(build(181, TMPDIR=str(other)) == original and records() == initial, "a new stage lost warm objects")

    # Partial refills must preserve hits and reproduce each missing record byte for byte.
    for offset, workers in enumerate(("1", "2")):
        missing = {p: p.read_bytes() for p in sorted(initial)[offset::2]}
        for p in missing:
            p.unlink()
        kept = records()
        require(build(181, QQ_CLANG_JOBS=workers) == original, "partial refill changed the linked image")
        require(changed(kept) == len(missing), "partial refill rewrote a hit")
        require(all(p.read_bytes() == data for p, data in missing.items()), "refilled object bytes changed")
    first, second = list(initial)[:2]
    wanted = first.read_bytes()
    first.write_bytes(second.read_bytes())
    require(build(181) == original and first.read_bytes() == wanted, "used another unit's object")
    first.write_bytes(wanted[:-1])
    require(build(181) == original and first.read_bytes() == wanted, "accepted a truncated record")

    warm = records()
    # Placement ignores the contents of strings, but object keys must include them.
    same_stamp_edit(step, b"###", b"##!")
    literal = build(181)
    require(changed(warm) == 1 and literal != original, "a string edit must change just the calling unit")
    warm = records()
    require(build(181, QQ_NO_CACHE="1") == literal and records() == warm, "string edit differed from fresh")
    same_stamp_edit(step, b"##!", b"###")
    require(build(181) == original and records() == warm, "reverting a string edit lost the original object")

    same_stamp_edit(step, b"val+1", b"val+2")
    edited = build(182, QQ_CLANG_JOBS="1")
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
    other_opt = build(181, "-O3", QQ_CLANG_JOBS="1")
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
    os.utime(copy, ns=(0, copy.stat().st_mtime_ns + 60_000_000_000))
    require(build(181, compiler=copy) == shared and records() == warm, "a compiler timestamp lost warm objects")
    same_stamp_edit(copy, b"changed compiler image", b"changed compiler bytes")
    require(build(181, compiler=copy) == shared and changed(warm) == n, "a same-size compiler edit reused objects")
    warm = records()
    tools = base / "tools"
    tools.mkdir()
    search = f"{tools}:/usr/bin:/bin"
    require(build(181, PATH=search) == shared and records() == warm, "an unused search path lost warm objects")
    wrapper = tools / "clang"
    log = base / "runs"
    wrapper.write_text('#!/bin/sh\nprintf "run\\n" >> "$RUNS"\nexec /usr/bin/clang "$@"\n')
    wrapper.chmod(0o700)
    require(build(181, PATH=search, RUNS=str(log)) == shared, "wrapped compiler output differed")
    require(len(log.read_text().splitlines()) == n + 1 and records() == warm, "skipped a wrapped driver command")
    # A C implementation affects one staged object. Its link name is in every generated unit's header.
    manifest = root / "qq.toml"
    manifest.write_text(MANIFEST.format(sources=json.dumps(BUNDLE)))
    (root / "other").mkdir()
    for i, name in enumerate(BUNDLE):
        (root / name).write_text(f"long give{i}(void) {{ return {i}; }}\n")
    source = entry.read_text()
    call = 'extern "give0" amount() int uses io\nmain() uint uses io mem:'
    entry.write_text(source.replace("main() uint uses io:", call)
                     .replace("step.bump(v)&255", "(step.bump(v)+amount() as uint)&255"))
    linked = build(181)
    staged = records("obj")
    require(changed(warm) == n and len(staged) == len(BUNDLE), "mixed build missed a cache")
    check_home(base, build, (181,), linked, generated=n)
    warm = records()
    same_stamp_edit(root / BUNDLE[0], b"return 0", b"return 2")
    edited = build(183)
    require(changed(staged, "obj") == 1 and records() == warm, "C body edit invalidated unrelated objects")
    staged = records("obj")
    require(edited != linked and build(183, QQ_NO_CACHE="1") == edited, "C body edit differed from fresh")
    same_stamp_edit(entry, b"give0", b"give1")
    renamed = build(182)
    require(changed(warm) == n and records("obj") == staged, "extern link name invalidated the wrong objects")
    warm = records()
    require(build(182, QQ_NO_CACHE="1") == renamed and records() == warm, "extern edit differed from fresh")
    manifest.unlink()

    # Printing enables a signal handler that pulls in a system header.
    entry.write_text(source.replace(" v=args_len()", " print_u(42)\n v=args_len()"))
    printed = build(181, stdout=b"42\n", QQ_NO_CACHE="1")
    require(build(181, stdout=b"42\n", QQ_CLANG_JOBS="1") == printed, "system header fallback changed the executable")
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
