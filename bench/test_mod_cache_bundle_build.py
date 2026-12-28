#!/usr/bin/env python3
"""Check that native release builds reuse staged C objects and link again."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_mod_cache_bundle import BUNDLE, EXTERN, LEFT, RIGHT, ROOT, same_stamp_edit, supported

if not __debug__:
    raise SystemExit("this test requires Python assertions")

MANIFEST = """name="bundle"
version="0.1.0"
[link]
c_sources={sources}
include_dirs=["other"]
search=["lib"]
libs=["separate"]
"""


def exercise(qq, base, ar):
    root = base / "project"
    cache = base / "cache"
    image = base / "app"
    library = root / "lib/libseparate.a"
    settings = dict(HOME=str(base), PATH="/usr/bin:/bin", TMPDIR=str(base),
                    QQ_CACHE_DIR=str(cache), QQ_STD=str(ROOT / "std"))

    def write(name, text):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(args, options=settings):
        return subprocess.run(args, cwd=root, env=options, capture_output=True, timeout=60)

    def archive(value):
        source = write("lib/separate.c", f"long separate(void) {{ return {value}; }}\n")
        obj = source.with_suffix(".o")
        for args in (["/usr/bin/clang", "-O2", "-c", source, "-o", obj],
                     [ar, "rcsD", library, obj]):
            proc = run(args)
            assert proc.returncode == 0 and not proc.stderr, proc

    def records():
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in cache.rglob("*.obj")}

    def build(value, *, compiler=qq, diagnostic=b"", release=True, opt="-O2", flags=(), **env):
        args = [compiler, "build", "-t", "native", opt, "-o", image, entry, *flags]
        if release:
            args.append("--release")
        proc = run(args, {**settings, **env})
        assert proc.returncode == int(value is None), proc
        assert (proc.stderr.count(diagnostic) == 1 if diagnostic else not proc.stderr), proc
        if value is None:
            return
        app = run([image])
        assert (app.returncode, app.stdout, app.stderr) == (value, b"", b""), app
        return image.read_bytes()

    def invalidates(value, count, **kwargs):
        before = records()
        image_bytes = build(value, **kwargs)
        after = records()
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        assert len(changed) == count, (count, changed)
        return image_bytes

    manifest = write("qq.toml", MANIFEST.format(sources=json.dumps(BUNDLE)))
    entry = write("src/main.qq", EXTERN + 'extern "separate" separate() int uses io\n'
                  "main() int uses io mem: l() + r() + separate()\n")
    left = write("left.c", LEFT)
    write("right.c", RIGHT)
    for i, name in enumerate(BUNDLE[2:]):
        write(name, f"int value{i}(void) {{ return {i}; }}\n")
    write("answer.h", '#include "value.h"\n')
    header = write("value.h", "enum { ANSWER = 19 };\n")
    write("other/unused.h", "enum { UNUSED = 0 };\n")
    write("extra/unused.h", "enum { UNUSED = 0 };\n")
    archive(17)

    # Run and explicitly uncached tests must not inherit release build reuse.
    proc = run([qq, "run", "--release", "-t", "native", entry])
    assert (proc.returncode, proc.stdout, proc.stderr) == (59, b"", b""), proc
    assert not records()
    case = write("src/bundle_test.qq", EXTERN + 'test "links both objects": assert(l()+r()==42)\n')
    proc = run([qq, "test", "--release", "--no-cache", "-t", "native", case])
    assert proc.returncode == 0 and b"PASS" in proc.stdout and not proc.stderr, proc
    assert not records()

    # A plain release build does not use the test executable cache.
    write("plain/qq.toml", 'name="plain"\nversion="0.1.0"\n')
    plain = write("plain/src/main.qq", "main() int: 0\n")
    proc = run([qq, "build", "--release", "-t", "native", "-o", image, plain])
    assert proc.returncode == 0 and not proc.stderr, proc
    assert not records() and not list(cache.rglob("*.bin"))

    cold = build(59)
    first = records()
    assert len(first) == len(BUNDLE), ("expected release builds to cache each staged C object", len(first))
    for path in first:
        os.utime(path, ns=(0, 0))
    warm = records()
    assert build(59) == cold and records() == warm

    # An unchanged bundle still links from the current archive bytes.
    initial = library.read_bytes()
    stamp = library.stat()
    archive(27)
    assert library.read_bytes() != initial and library.stat().st_size == len(initial)
    os.utime(library, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    linked = build(69)
    assert linked != cold and records() == warm
    assert build(69, QQ_NO_CACHE="1") == linked and records() == warm
    assert build(69, QQ_CACHE_DIR="", XDG_CACHE_HOME=str(base / "implicit")) == linked
    assert not list((base / "implicit").rglob("*.obj"))
    build(69, release=False, QQ_CACHE_DIR=str(base / "dev"))
    assert not list((base / "dev").rglob("*.obj"))
    for flag, name in (("-g", "debug"), ("--profile", "profile")):
        build(69, flags=(flag,), QQ_CACHE_DIR=str(base / name))
        assert not list((base / name).rglob("*.obj")), flag

    same_stamp_edit(header, b"19", b"29")
    edited = invalidates(79, 1)
    assert build(79, QQ_NO_CACHE="1") == edited
    same_stamp_edit(manifest, b'["other"]', b'["extra"]')
    assert invalidates(79, len(BUNDLE)) == edited
    invalidates(79, len(BUNDLE), opt="-O3")

    clone = base / "qq-trailer"
    shutil.copy2(qq, clone)
    with clone.open("ab") as stream:
        stream.write(b"bundle compiler version one")
    invalidates(79, len(BUNDLE), compiler=clone)
    same_stamp_edit(clone, b"bundle compiler version one", b"bundle compiler version two")
    invalidates(79, len(BUNDLE), compiler=clone)

    # A warning must be visible on every invocation and never saved as an object.
    before = records()
    left.write_text("int left(void) { char x = 300; return x; }\n")
    diagnostic = b"[-Wconstant-conversion]"
    warned = build(94, diagnostic=diagnostic)
    assert build(94, diagnostic=diagnostic) == warned and records() == before
    left.write_text("#error bundle_changed\n")
    build(None, diagnostic=b"error: bundle_changed")
    assert records() == before and image.read_bytes() == warned


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    ar = shutil.which("ar", path="/usr/bin:/bin")
    if not ar or not supported():
        print("SKIP release C object reuse needs x86-64 glibc Linux, system Clang and ar")
        return
    with tempfile.TemporaryDirectory() as tmp:
        exercise(args.qq.resolve(), Path(tmp).resolve(), ar)
    print("PASS release C object reuse, fresh links, input invalidation and diagnostic replay")


if __name__ == "__main__":
    main()
