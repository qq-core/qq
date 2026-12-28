#!/usr/bin/env python3
"""Check staged object reuse and fresh archive and shared library links."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_mod_cache_bundle import BUNDLE, EXTERN, LEFT, RIGHT, ROOT, require, same_stamp_edit, supported


MANIFEST = """name="bundle"
version="0.1.0"
[link]
c_sources={sources}
search=["lib"]
libs=["separate"]
"""
MODES = {"staticlib": "a", "so": "so"}


def exercise(qq, base, ar):
    root = base / "project"
    cache = base / "cache"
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

    def quiet(args, options=settings):
        proc = run(args, options)
        require(proc.returncode == 0 and not proc.stderr, proc)

    def archive(value):
        src = write("lib/separate.c", f"long separate(void) {{ return {value}; }}\n")
        obj = src.with_suffix(".o")
        quiet(["/usr/bin/clang", "-O2", "-c", src, "-o", obj])
        quiet([ar, "rcsD", library, obj])

    def records(directory=cache):
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in directory.rglob("*.obj")}

    def build(mode, value, *, release=True, opt="-O2", flags=(), diagnostic=b"", **env):
        out = root / ("libbundle." + MODES[mode])
        args = [qq, "build", "-t", mode, opt, "-o", out, entry, *flags]
        if release:
            args.append("--release")
        proc = run(args, {**settings, **env})
        require(proc.returncode == int(value is None), proc)
        require(proc.stderr.count(diagnostic) == 1 if diagnostic else not proc.stderr, proc)
        if value is None:
            return out.read_bytes()
        consumer = root / "consumer"
        inputs = [out, library] if mode == "staticlib" else [out, f"-Wl,-rpath,{root}"]
        quiet(["/usr/bin/clang", runner, *inputs, "-lm", "-o", consumer])
        proc = run([consumer])
        require((proc.returncode, proc.stdout, proc.stderr) == (value, b"", b""), proc)
        return out.read_bytes()

    def changed(mode, value, count, **kwargs):
        before = records()
        artifact = build(mode, value, **kwargs)
        after = records()
        names = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        require(len(names) == count, (mode, count, len(names)))
        return artifact

    write("qq.toml", MANIFEST.format(sources=json.dumps(BUNDLE)))
    entry = write("src/bundle.qq", EXTERN + 'extern "separate" separate() int uses io\n'
                  "bundle_total() int uses io mem: l() + r() + separate()\n")
    runner = write("consumer.c", "long bundle_total(void);\nint main(void) { return (int)bundle_total(); }\n")
    left = write("left.c", '#if defined(QQ_STATIC)\n#define OFFSET 10\n#else\n#define OFFSET 0\n#endif\n'
                 + LEFT.replace("int left", "long left").replace("return ANSWER", "return ANSWER + OFFSET"))
    write("right.c", RIGHT.replace("int right", "long right"))
    for i, name in enumerate(BUNDLE[2:]):
        write(name, f"int value{i}(void) {{ return {i}; }}\n")
    write("answer.h", '#include "value.h"\n')
    header = write("value.h", "enum { ANSWER = 19 };\n")
    archive(17)

    # QQ_STATIC changes the C result and must separate static and shared objects.
    static = build("staticlib", 69)
    first = records()
    require(len(first) == len(BUNDLE), ("expected release library objects", len(first)))
    shared = changed("so", 59, len(BUNDLE))
    require(first.keys() < records().keys() and len(records()) == 2 * len(BUNDLE),
            "static and shared objects must occupy distinct records")
    for path in records():
        os.utime(path, ns=(0, 0))
    for mode, value, artifact in (("staticlib", 69, static), ("so", 59, shared)):
        (root / ("libbundle." + MODES[mode])).unlink()
        require(changed(mode, value, 0) == artifact, (mode, "warm library differs"))
        off = base / f"off-{mode}"
        require(build(mode, value, QQ_NO_CACHE="1", QQ_CACHE_DIR=str(off)) == artifact and not records(off),
                (mode, "uncached library or object records differ"))

    # Replacing an external archive must relink the shared library with no staged object changes.
    original = library.read_bytes()
    stamp = library.stat()
    archive(27)
    require(library.read_bytes() != original and library.stat().st_size == len(original), library)
    os.utime(library, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    require(changed("so", 69, 0) != shared, "the shared link missed the replacement archive")
    require(changed("staticlib", 79, 0) == static, "the static archive absorbed external library bytes")

    same_stamp_edit(header, b"19", b"29")
    edited = {}
    for mode, value in (("staticlib", 89), ("so", 79)):
        edited[mode] = changed(mode, value, 1)
        require(edited[mode] == changed(mode, value, 0, QQ_NO_CACHE="1"),
                (mode, "nested header edit differs from an uncached build"))
    require(changed("so", 79, len(BUNDLE), opt="-O3") == changed("so", 79, 0, opt="-O3", QQ_NO_CACHE="1"),
            "optimized shared library differs from an uncached build")

    xdg = base / "xdg"
    require(build("so", 79, QQ_CACHE_DIR="", XDG_CACHE_HOME=str(xdg)) == edited["so"],
            "XDG lookup changed the shared library")
    require(len(records(xdg / "qq/check_cache")) == len(BUNDLE), "missing XDG library objects")
    ignored_xdg = base / "ignored-xdg"
    require(changed("so", 79, 0, XDG_CACHE_HOME=str(ignored_xdg)) == edited["so"] and not records(ignored_xdg),
            "XDG cache directory took precedence over the explicit object cache")
    require(build("so", 79, QQ_CACHE_DIR="", XDG_CACHE_HOME="") == edited["so"]
            and not records(base / ".cache"), "implicit home cache admitted library reuse")
    for mode, value in (("staticlib", 89), ("so", 79)):
        for name, release, flags in (("dev", False, ()), ("debug", True, ("-g",))):
            alternate = base / f"{mode}-{name}"
            build(mode, value, release=release, flags=flags, QQ_CACHE_DIR=str(alternate))
            require(not records(alternate), (mode, name))

    # A diagnostic remains visible on each invocation. Failure preserves the last artifact.
    left.write_text("long left(void) { char x = 300; return x; }\n")
    warning = b"[-Wconstant-conversion]"
    warned = changed("so", 94, 0, diagnostic=warning)
    require(changed("so", 94, 0, diagnostic=warning) == warned, "warning replay changed the library")
    left.write_text("#error bundle_changed\n")
    require(changed("so", None, 0, diagnostic=b"error: bundle_changed") == warned,
            "failed build changed the last successful library")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    ar = shutil.which("ar", path="/usr/bin:/bin")
    if not ar or not supported():
        print("SKIP release C library object reuse needs x86-64 glibc Linux, system Clang and ar")
        return
    with tempfile.TemporaryDirectory() as tmp:
        exercise(args.qq.resolve(), Path(tmp).resolve(), ar)
    print("PASS C library object reuse, fresh library links, input invalidation and diagnostics")


if __name__ == "__main__":
    main()
