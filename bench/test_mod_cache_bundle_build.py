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

from test_mod_cache_bundle import BUNDLE, EXTERN, LEFT, RIGHT, ROOT, check_home, require, same_stamp_edit, supported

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
            require(proc.returncode == 0 and not proc.stderr, proc)

    def records(directory=cache):
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in directory.rglob("*.obj")}

    def build(value, *, compiler=qq, diagnostic=b"", release=True, opt="-O2", flags=(), **env):
        args = [compiler, "build", "-t", "native", opt, "-o", image, entry, *flags]
        if release:
            args.append("--release")
        proc = run(args, {**settings, **env})
        require(proc.returncode == int(value is None), proc)
        require(proc.stderr.count(diagnostic) == 1 if diagnostic else not proc.stderr, proc)
        if value is None:
            return proc.stderr
        app = run([image])
        require((app.returncode, app.stdout, app.stderr) == (value, b"", b""), app)
        return image.read_bytes()

    def invalidates(value, count, **kwargs):
        before = records()
        image_bytes = build(value, **kwargs)
        after = records()
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        require(len(changed) == count, (count, changed))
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
    require((proc.returncode, proc.stdout, proc.stderr) == (59, b"", b""), proc)
    require(not records(), "run wrote release build object records")
    case = write("src/bundle_test.qq", EXTERN + 'test "links both objects": assert(l()+r()==42)\n')
    proc = run([qq, "test", "--release", "--no-cache", "-t", "native", case])
    require(proc.returncode == 0 and b"PASS" in proc.stdout and not proc.stderr, proc)
    require(not records(), "uncached test wrote release build object records")

    # A plain release build does not use the test executable cache.
    write("plain/qq.toml", 'name="plain"\nversion="0.1.0"\n')
    plain = write("plain/src/main.qq", "main() int: 0\n")
    proc = run([qq, "build", "--release", "-t", "native", "-o", image, plain])
    require(proc.returncode == 0 and not proc.stderr, proc)
    require(not records() and not list(cache.rglob("*.bin")), "plain build populated the test cache")

    cold = build(59)
    first = records()
    require(len(first) == len(BUNDLE), ("expected release builds to cache each staged C object", len(first)))
    for path in first:
        os.utime(path, ns=(0, 0))
    warm = records()
    require(build(59) == cold and records() == warm, "warm build changed the image or rewrote objects")

    # An unchanged bundle still links from the current archive bytes.
    initial = library.read_bytes()
    stamp = library.stat()
    archive(27)
    require(library.read_bytes() != initial and library.stat().st_size == len(initial),
            "the archive edit must change bytes without changing size")
    os.utime(library, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    linked = build(69)
    require(linked != cold and records() == warm, "archive edit did not relink with the existing staged objects")
    require(build(69, QQ_NO_CACHE="1") == linked and records() == warm,
            "uncached relink changed the image or object records")
    xdg = base / "xdg"
    xdg_cache = xdg / "qq/check_cache"
    xdg_env = {"QQ_CACHE_DIR": "", "XDG_CACHE_HOME": str(xdg)}
    require(build(69, **xdg_env) == linked, "the XDG cache directory changed the image")
    xdg_cold = records(xdg_cache)
    require(len(xdg_cold) == len(BUNDLE) and xdg_cold.keys() == {xdg_cache / p.relative_to(cache) for p in warm},
            "expected the same staged records in the XDG cache directory")
    for path in xdg_cold:
        os.utime(path, ns=(0, 0))
    xdg_warm = records(xdg_cache)
    require(build(69, **xdg_env) == linked and records(xdg_cache) == xdg_warm,
            "a warm XDG build changed the image or rewrote objects")
    require(build(69, XDG_CACHE_HOME=str(base / "ignored")) == linked and records() == warm
            and not records(base / "ignored"), "QQ_CACHE_DIR must still take precedence")
    check_home(base, build, (69,), linked)
    build(69, release=False, QQ_CACHE_DIR=str(base / "dev"))
    require(not list((base / "dev").rglob("*.obj")), "a development build admitted object reuse")
    for flag, name in (("-g", "debug"), ("--profile", "profile")):
        build(69, flags=(flag,), QQ_CACHE_DIR=str(base / name))
        require(not list((base / name).rglob("*.obj")), flag)

    same_stamp_edit(header, b"19", b"29")
    edited = invalidates(79, 1)
    require(build(79, **xdg_env, QQ_NO_CACHE="1") == edited and records(xdg_cache) == xdg_warm,
            "an uncached XDG build changed the image or its object records")
    require(build(79, **xdg_env) == edited, "a nested header edit differs between cache directories")
    xdg_edited = records(xdg_cache)
    require(xdg_edited.keys() > xdg_warm.keys() and len(xdg_edited) == len(xdg_warm) + 1
            and all(xdg_edited[p] == stamp for p, stamp in xdg_warm.items()),
            "expected one new XDG object after the same-size header edit")
    same_stamp_edit(manifest, b'["other"]', b'["extra"]')
    require(invalidates(79, 1) == edited, "include directory edit changed the compiled image")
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
    require(build(94, diagnostic=diagnostic) == warned and records() == before,
            "repeated warnings changed the image or object records")
    left.write_text("#error bundle_changed\n")
    build(None, diagnostic=b"error: bundle_changed")
    require(records() == before and image.read_bytes() == warned,
            "a failed build changed the last successful image or its object records")

    # A warning from a worker must follow the ordinary driver and precede the next error.
    left.write_text("#warning first_unit\n" + LEFT)
    write("right.c", "int right(void) { char x = 300; return x; }\n")
    third = root / BUNDLE[2]
    original = third.read_bytes()
    third.write_text("#error third_unit\n")
    first, last = b"warning: first_unit", b"error: third_unit"
    log = build(None, diagnostic=last, QQ_CLANG_JOBS="2")
    require(log.count(first) == log.count(diagnostic) == 1
            and log.index(first) < log.index(diagnostic) < log.index(last),
            "mixed C diagnostics were repeated, missing or out of order")
    require(records() == before and image.read_bytes() == warned, "failed C batch changed the image or object records")
    third.write_bytes(original)

    # Two units reach one header and the last unit finds the same basename through -I.
    shared = write("shared/adjust.h", '#include "amount.h" // shared\n')
    leaf = write("shared/amount.h", "enum { ADJUST = 11 };\n")
    distinct = write("extra/adjust.h", "enum { ADJUST = 12 };\n")
    write("answer.h", '#include "value.h"\n#include "shared/adjust.h"\n')
    left.write_text(LEFT.replace("return ANSWER", "return ANSWER + ADJUST"))
    adjusted = RIGHT.replace("return 23", "return 23 + ADJUST")
    right = write("right.c", '#include "shared/adjust.h"\n' + adjusted)
    write(BUNDLE[-1], '#include <adjust.h>// distinct\nlong last(void) { return ADJUST; }\n')
    entry.write_text(EXTERN + 'extern "separate" separate() int uses io\n'
                     'extern "last" last() int uses io\nmain() int uses io mem: l() + r() + separate() + last()\n')
    shared_image = invalidates(113, 3)
    require(invalidates(113, 0) == shared_image, "a warm build with shared headers changed the image")
    same_stamp_edit(leaf, b"11", b"13")
    require(invalidates(117, 2) == build(117, QQ_NO_CACHE="1"),
            "shared nested header edit differs from the uncached image")
    same_stamp_edit(distinct, b"12", b"17")
    require(invalidates(122, 1) == build(122, QQ_NO_CACHE="1"), "distinct header edit differs from the uncached image")

    # The first hash is inside a block comment. Only the second include is active.
    original = shared.read_bytes()
    shared.write_text('/*\n#include "amount.h" // */ #include "actual.h"\n')
    actual = write("shared/actual.h", "enum { ADJUST = 14 };\n")
    require(invalidates(124, 0) == build(124, QQ_NO_CACHE="1"), "missed a directive after a block comment")
    same_stamp_edit(actual, b"14", b"15")
    require(invalidates(126, 0) == build(126, QQ_NO_CACHE="1"), "missed a change to the active include")
    shared.write_bytes(original)

    # The shared node is already memoized, but its child is too deep from right.c.
    target = "shared/adjust.h"
    for i in range(15):
        name = f"chain{i}.h"
        write(name, f'#include "{target}"\n')
        target = name
    right.write_text(f'#include "{target}"\n' + adjusted)
    require(invalidates(122, 0) == build(122, QQ_NO_CACHE="1"), "deep include differs from the uncached image")

    include_shared = '#include "shared/adjust.h"\n'
    right.write_text(include_shared * 2 + adjusted)
    shared.write_text('#pragma once // repeated\n#ifndef __cplusplus /* C */\n'
                      '#include "amount.h" /* shared value */\n#endif\n')
    once = invalidates(122, 2)
    require(once == build(122, QQ_NO_CACHE="1") and invalidates(122, 0) == once,
            "a repeated pragma once include changed the compiled image")
    same_stamp_edit(leaf, b"13", b"15")
    require(invalidates(126, 2) == build(126, QQ_NO_CACHE="1"),
            "an edit below pragma once must rebuild both dependent objects")

    # A block that started earlier can end before the predefined macro.
    shared.write_text('#pragma once\n/*\n#ifndef __cplusplus // */ '
                      'enum { ADJUST = 15 + 0 * sizeof(__FILE__) };\n')
    require(invalidates(126, 0) == build(126, QQ_NO_CACHE="1"), "cached a file macro after a block comment")

    # An empty include is part of the staged graph and can change future builds.
    optional = write("shared/optional.h", "")
    shared.write_text('#pragma once\n#include "amount.h"\n#include "optional.h"\n')
    empty = invalidates(126, 2)
    require(empty == build(126, QQ_NO_CACHE="1") and invalidates(126, 0) == empty,
            "the empty header changed the compiled image or prevented object reuse")
    stamp = optional.stat()
    optional.write_text("#define ADJUST 16\n")
    os.utime(optional, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    edited = invalidates(128, 2)
    require(edited != empty and edited == build(128, QQ_NO_CACHE="1"),
            "a changed empty header did not invalidate both dependent objects")
    optional.write_bytes(b"")
    os.utime(optional, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    require(invalidates(126, 0) == empty, "restoring the empty header changed replay")

    # Both consumers depend on the exact bytes of simple and numeric escapes.
    for expression, old, new in [(r"'\n' + '\0'", rb"\n", rb"\t"), (r"'\x2' + '\10'", rb"\x2", rb"\x1")]:
        optional.write_text(f"#define ADJUST ({expression})\n")
        escaped = invalidates(116, 2)
        require(escaped == build(116, QQ_NO_CACHE="1") and invalidates(116, 0) == escaped,
                "a warm build with escaped characters changed the image")
        same_stamp_edit(optional, old, new)
        edited = invalidates(114, 2)
        require(edited != escaped and edited == build(114, QQ_NO_CACHE="1"),
                "an escape edit missed a dependent object")
        same_stamp_edit(optional, new, old)
        require(invalidates(116, 0) == escaped, "restoring the escaped header changed replay")

    # Even the second backslash can splice a physical line before tokenization.
    for text in ("#define ADJUST 1\\\n8\n", "/*\\\\\n*/\n#define ADJUST 18\n", "#define ADJUST '\\x1\\\n2'\n"):
        optional.write_text(text)
        require(invalidates(132, 0) == build(132, QQ_NO_CACHE="1"), "cached a line continuation")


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
