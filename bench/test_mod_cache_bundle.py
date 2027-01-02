#!/usr/bin/env python3
"""Exercise reuse and invalidation of staged C objects on native Linux."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = """name="bundle"
version="0.1.0"
[link]
c_sources={sources}
include_dirs=["other"]
"""
BUNDLE = ["left.c", "right.c", *(f"u{i}.c" for i in range(14))]
EXTERN = """extern "left" l() int uses io
extern "right" r() int uses io
"""
LEFT = '#include "answer.h"\n_Static_assert(sizeof(int) == 4, "int width");\nint left(void) { return ANSWER; }\n'
RIGHT = "int right(void) { return 23; }\n"


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check_home(base, build, args, expected, generated=None):
    root = base / ".cache/qq/check_cache"
    settings = {"QQ_CACHE_DIR": "", "XDG_CACHE_HOME": ""}

    def records():
        return {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.suffix in (".obj", ".gco")}

    require(not records(), "explicit cache selection also populated HOME")
    require(build(*args, **settings) == expected, "the default cache changed the linked output")
    cold = records()
    require(sum(p.suffix == ".obj" for p in cold) == len(BUNDLE), "missing staged objects in HOME")
    if generated is not None:
        require(sum(p.suffix == ".gco" for p in cold) == generated, "missing generated objects in HOME")
    for p in cold:
        os.utime(p, ns=(0, 0))
    warm = records()
    require(build(*args, **settings) == expected and records() == warm, "a warm HOME build rewrote objects")


def same_stamp_edit(path, old, new):
    stamp = path.stat()
    data = path.read_bytes()
    require(len(old) == len(new) and old in data and old != new, path)
    path.write_bytes(data.replace(old, new, 1))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))


def supported():
    cc = Path("/usr/bin/clang").resolve()
    if not (sys.platform == "linux" and platform.machine() == "x86_64" and cc.is_file()
            and (cc.parent in (Path("/usr/bin"), Path("/bin")) or cc.match("/usr/lib/llvm-*/bin/clang"))
            and Path("/lib64/ld-linux-x86-64.so.2").is_file()
            and Path("/etc/ld.so.cache").is_file() and not Path("/etc/ld.so.preload").exists()):
        return False
    fields = {"vendor_id", "cpu family", "model", "stepping", "microcode", "cpuid level", "flags"}
    try:
        blocks = Path("/proc/cpuinfo").read_text().strip().split("\n\n")
    except OSError:
        return False
    profiles = [tuple(line for line in block.splitlines() if line.partition(":")[0].strip() in fields)
                for block in blocks]
    if len(profiles[0]) != len(fields) or any(p != profiles[0] for p in profiles):
        return False
    # Older drivers cannot disable the default configuration on object misses.
    probe = subprocess.run(["/usr/bin/clang", "--no-default-config", "-###", "-std=c11", "-c", "-x", "c",
                            "/dev/null", "-o", "/dev/null"], env={"PATH": "/usr/bin:/bin"},
                           capture_output=True, timeout=10)
    return probe.returncode == 0 and b' "-cc1" ' in probe.stderr and b' "-emit-obj" ' in probe.stderr


def exercise(qq, base):
    root = base / "project"
    cache = base / "cache"
    settings = dict(HOME=str(base), PATH="/usr/bin:/bin", TMPDIR=str(base),
                    QQ_CACHE_DIR=str(cache), QQ_STD=str(ROOT / "std"))

    def write(name, text):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def rows():
        return {p: p.stat().st_mtime_ns for p in cache.rglob("*.obj")}

    def test(code, *flags, compiler=qq, diagnostic=b"", **env):
        if code is not None:
            source = EXTERN + f'test "links both objects": assert(l()+r()=={code})\n'
            if case.read_text() != source:
                case.write_text(source)
        args = [compiler, "test", "-t", "native", *flags, case]
        proc = subprocess.run(args, cwd=root, env={**settings, **env}, capture_output=True, timeout=35)
        require(proc.returncode == int(code is None), proc)
        require(diagnostic in proc.stderr if diagnostic else not proc.stderr, proc)
        require((b"PASS" in proc.stdout) == (code is not None), proc)
        return proc.stdout

    def check_edit(code, *flags, compiler=qq, count=1):
        prior = rows()
        got = test(code, *flags, compiler=compiler)
        current = rows()
        require(sum(prior.get(p) != stamp for p, stamp in current.items()) == count, (prior, current))
        require(test(code, *flags, "--no-cache", compiler=compiler) == got and rows() == current,
                "uncached comparison changed output or records")

    manifest = write("qq.toml", MANIFEST.format(sources=json.dumps(BUNDLE[:8])))
    for i, name in enumerate(BUNDLE[2:]):
        write(name, f"int value{i}(void) {{ return {i}; }}\n")
    case = write("src/bundle_test.qq", EXTERN + 'test "links both objects": assert(l()+r()==42)\n')
    left = write("left.c", LEFT)
    right = write("right.c", RIGHT)
    guard = '#ifdef __cplusplus\nextern "C" {\n#endif\n'
    end = "#ifdef __cplusplus\n}\n#endif\n"
    included = guard + '#include "value.h"\n' + end
    header = write("answer.h", "#ifndef ANSWER_H\n#define ANSWER_H\n" + included + "#endif\n")
    value = write("value.h", "enum { ANSWER = 19 };\n")
    write("other/answer.h", "enum { ANSWER = 17 };\n")
    write("extra/unused.h", "enum { UNUSED = 0 };\n")

    original = test(42)
    require(not rows(), "small bundle created object records")
    manifest.write_text(MANIFEST.format(sources=json.dumps(BUNDLE)))
    require(test(42, "--no-cache") == original and not rows(), "--no-cache changed output or created records")
    require(test(42, QQ_NO_CACHE="1") == original and not rows(), "QQ_NO_CACHE changed output or created records")
    require(test(42) == original, "admitting the full bundle changed test output")
    initial = rows()
    require(len(initial) == len(BUNDLE), ("expected staged C objects for the full bundle", initial))
    for p in initial:
        require(p.read_bytes()[:4] == b"\x7fELF" and p.stat().st_mode & 0o777 == 0o600,
                "invalid staged object contents or mode")
        os.utime(p, ns=(0, 0))
    require(test(42) == original and rows() == dict.fromkeys(initial, 0),
            "warm test changed output or rewrote an object")
    require(test(42, "--no-cache") == original and rows() == dict.fromkeys(initial, 0),
            "uncached test changed output or object records")

    cc = Path("/usr/bin/clang").resolve()
    major = cc.parent.parent.name.removeprefix("llvm-")
    if (cc.match("/usr/lib/llvm-*/bin/clang") and major.isascii() and major.isdecimal()
            and 16 <= int(major) < 1 << 64):
        search = f"{cc.parent}:/usr/bin:/bin"
        require(test(42, PATH=search) == test(42, "--no-cache", PATH=search) == original,
                "direct Clang selection changed test output")
        direct = rows()
        require(len(direct.keys() - initial.keys()) == len(BUNDLE), "missing separate packaged Clang objects")
        require(test(42, PATH=search) == original and rows() == direct, "direct Clang selection lost warm objects")
        require(test(42) == original and rows() == direct, "restoring the system path displaced an object")

    # Restore the record even when its path is occupied by a different valid object.
    one, two = list(initial)[:2]
    wanted = one.read_bytes()
    one.write_bytes(two.read_bytes())
    require(test(42) == original and one.read_bytes() == wanted,
            "quiet recompilation did not restore the expected object")

    alternate = base / "off-cache"
    tools = base / "tools"
    tools.mkdir()
    wrapper = tools / "clang"
    wrapper.write_text('#!/bin/sh\nexec /usr/bin/clang "$@"\n')
    wrapper.chmod(0o700)
    require(test(42, QQ_CACHE_DIR=str(alternate), PATH=f"{tools}:/usr/bin:/bin") == original,
            "a driver wrapper changed test output")
    require(not list(alternate.rglob("*.obj")), "a driver wrapper admitted object reuse")
    write("local_headers/value.h", "enum { ANSWER = 71 };\n")
    require(test(42, QQ_CACHE_DIR=str(alternate), CPATH=str(root / "local_headers")) == original,
            "CPATH changed test output")
    require(not list(alternate.rglob("*.obj")), "CPATH admitted object reuse")
    tune = "glibc.cpu.hwcaps=-AVX2,-FMA,-AVX512F,-AVX512VL,-SSE4_2"
    require(test(42, QQ_CACHE_DIR=str(alternate), GLIBC_TUNABLES=tune) == original,
            "GLIBC_TUNABLES changed test output")
    require(not list(alternate.rglob("*.obj")), "GLIBC_TUNABLES admitted object reuse")

    same_stamp_edit(value, b"19", b"29")
    check_edit(52)
    same_stamp_edit(right, b"23", b"11")
    check_edit(40)
    check_edit(40, "-O2", count=len(BUNDLE))
    check_edit(40, "-O0", count=0)
    # The interpreter needs no C objects. Only the comparison driver can publish this set.
    pure = write("src/compare.qq", 'test "compare": assert(6*7==42)\n')
    prior = rows()
    args = [qq, "test", "-t", "interp", "--diff", "-Os", pure]
    proc = subprocess.run(args, cwd=root, env=settings, capture_output=True, timeout=35)
    require(proc.returncode == 0 and not proc.stderr and b"PASS" in proc.stdout, proc)
    require(len(rows().keys() - prior.keys()) == len(BUNDLE), "comparison ignored -Os")
    check_edit(40, "-Os", count=0)
    check_edit(40, "--release", count=len(BUNDLE))
    check_edit(40, "--release", "-O0", count=0)
    manifest.write_text(manifest.read_text().replace('"other"', '"other","extra"'))
    # Only left.c can search the include directories.
    check_edit(40)

    clone = base / "qq-trailer"
    shutil.copy2(qq, clone)
    with clone.open("ab") as image:
        image.write(b"compiler version one")
    check_edit(40, compiler=clone, count=len(BUNDLE))
    same_stamp_edit(clone, b"version one", b"version two")
    check_edit(40, compiler=clone, count=len(BUNDLE))

    # Search order and the contents of the chosen header both affect the object.
    header.unlink()
    check_edit(28)
    write("other/answer.h", '#include "nested/value.h"\n')
    nested = write("other/nested/value.h", "enum { ANSWER = 18 };\n")
    write("extra/answer.h", "enum { ANSWER = 26 };\n")
    check_edit(29)
    same_stamp_edit(nested, b"18", b"31")
    check_edit(42)

    write("answer.h", "enum { ANSWER = 37 };\n")
    check_edit(48)
    prior = rows()
    same_stamp_edit(nested, b"31", b"32")
    require(test(48) == test(48, "--no-cache") and rows() == prior,
            "an edited shadowed include changed output or object records")
    left.write_text(LEFT.replace('"answer.h"', "<answer.h>"))
    check_edit(43)
    left.write_text(LEFT)
    same_stamp_edit(manifest, b'"other","extra"', b'"extra","other"')
    header.unlink()
    check_edit(37)
    (root / "extra/answer.h").unlink()
    check_edit(43)

    prior = rows()
    write("other/answer.h", '#error header_changed\n')
    test(None, diagnostic=b"header_changed")
    require(rows() == prior, "a failing compilation changed object records")

    # Includes outside the private search path stay on the driver path.
    left.write_text("#include <limits.h>\nint left(void) { return CHAR_BIT; }\n")
    require(test(19) == test(19, "--no-cache") and rows() == prior,
            "a system include changed output or admitted object reuse")
    same_stamp_edit(root / BUNDLE[-1], b"return 13", b"return 17")
    check_edit(19)
    prior = rows()
    left.write_text(LEFT)

    # A stateful pragma stays on the ordinary driver path.
    write("answer.h", "#pragma pack(push, 1)\nstruct Packed { char mark; int value; };\n"
          "enum { ANSWER = 56 + sizeof(struct Packed) };\n#pragma pack(pop)\n")
    require(test(72) == test(72, "--no-cache") and rows() == prior,
            "a header pragma changed output or admitted object reuse")

    # A linkage guard does not admit an unrelated predefined macro.
    header.write_text(guard + "enum { ANSWER = __LINE__ > 0 ? 41 : 0 };\n" + end)
    require(test(52) == test(52, "--no-cache") and rows() == prior,
            "a predefined macro inside a linkage guard entered the cache")

    # Clang ends the macro at a bare carriage return. Only the CRLF form can reuse its object.
    header.write_bytes(b"#define BASE 40\r\nenum { ANSWER = BASE + 1 };\n")
    check_edit(52)
    check_edit(52, count=0)
    same_stamp_edit(header, b"\r\n", b"\r ")
    prior = rows()
    require(test(52) == test(52, "--no-cache") and rows() == prior,
            "a bare carriage return joined two C lines in the object cache")

    # Literal include fragments use the same cache rules as .h files.
    left.write_text(LEFT.replace('"answer.h"', '"values.inc"'))
    write("values.inc", '#include "value.def"\n')
    write("value.def", '#include "id"\n')
    write("id", '#include "x"\n')
    definition = write("x", "enum { ANSWER = 41 };\n")
    check_edit(52)
    same_stamp_edit(definition, b"41", b"53")
    check_edit(64)
    prior = rows()

    # A quiet-only cache must preserve diagnostics from an admitted source on each build.
    left.write_text("int left(void) { char x = 300; return x; }\n")
    same_stamp_edit(right, b"11", b"12")
    for _ in range(2):
        test(56, diagnostic=b"[-Wconstant-conversion]", QQ_CLANG_JOBS="2")
        current = rows()
        require(prior.items() <= current.items() and len(current) == len(prior) + 1,
                "a warning hid the quiet edit or published its own object")



def exercise_reachable_headers(qq, base):
    root = base / "reachable"
    root.mkdir()
    (root / "other").mkdir()
    (root / "qq.toml").write_text(MANIFEST.format(sources='["left.c"]'))
    (root / "left.c").write_text(LEFT)
    source, header, leaf = (root / name for name in ("test.qq", "answer.h", "leaf.h"))
    large = "/*" + " " * (1 << 20) + "*/\n"
    # The unrelated include directory must not admit a small local header.
    (root / "other/answer.h").write_text(large + "enum { ANSWER = 71 };\n")
    leaf.write_text("enum { ANSWER = 19 };\n")
    header.write_text('#include "leaf.h"\n')
    cache = base / "reachable-cache"
    settings = dict(HOME=str(base), PATH="/usr/bin:/bin", TMPDIR=str(base),
                    QQ_CACHE_DIR=str(cache), QQ_STD=str(ROOT / "std"))

    def test(value, *flags):
        source.write_text(f'extern "left" l() int uses io\ntest "header": assert(l()=={value})\n')
        proc = subprocess.run([qq, "test", "--release", "-t", "native", *flags, source],
                              cwd=root, env=settings, capture_output=True, timeout=35)
        if proc.returncode or proc.stderr or b"1 tests, 1 passed, 0 failed" not in proc.stdout:
            raise RuntimeError((proc.returncode, proc.stdout, proc.stderr))
        return proc.stdout

    def records():
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in cache.rglob("*.obj")}

    test(19)
    if records():
        raise RuntimeError("an unreferenced large header admitted the small bundle")
    leaf.write_text(large + leaf.read_text())
    if test(19) != test(19, "--no-cache"):
        raise RuntimeError("large nested include changed test output")
    before = records()
    if len(before) != 1:
        raise RuntimeError("large nested include did not admit the object cache")
    test(19)
    if records() != before:
        raise RuntimeError("unchanged nested include rewrote the cached object")
    same_stamp_edit(leaf, b"19", b"37")
    if test(37) != test(37, "--no-cache"):
        raise RuntimeError("an edited nested include changed cached test output")
    after = records()
    if len(after) != 2 or before.items() - after.items():
        raise RuntimeError("same-size nested include edit did not create a new object")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    if not supported():
        print("SKIP staged C object reuse requires a supported x86-64 glibc Linux host and system Clang")
        return
    with tempfile.TemporaryDirectory() as tmp:
        exercise(args.qq.resolve(), Path(tmp).resolve())
        exercise_reachable_headers(args.qq.resolve(), Path(tmp).resolve())
    print("PASS native test reuse, invalidation and ordinary compilation for staged C objects")


if __name__ == "__main__":
    main()
