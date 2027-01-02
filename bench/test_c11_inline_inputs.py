#!/usr/bin/env python3
"""Check translation unit reuse after editing a small helper or widening a function body."""

import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile


def expect(condition, message):
    if not condition:
        raise AssertionError(message)


def fixture(source, groups=40, *, tables=False):
    step = source / "step.qq"
    step.write_text("base(x uint) uint: x+1\npub bump(x uint) uint: base(x)+3\n")
    leaves = 800 // groups
    modules = [f"group_{i:02}" for i in range(groups)]
    for i, name in enumerate(modules):
        code = []
        for j in range(leaves):
            code.extend((f"leaf_{j}(x uint) uint:", f" v=x+{i * leaves + j}"))
            code.extend(f" v=(v^{k})&65535" for k in range(23))
            code.append(" v")
        if tables and i == 3:
            # Captures insert storage before a real call next to a long string.
            data = "qqf_0." * 90
            code.extend(("local(x uint) uint: x+1", "pub run(x uint) uint:", " y=local(x)",
                         f' s="{data}"', " v=if s[0]=='q': y-1 else: y"))
            for k in range(8):
                code.extend((f" f{k}=|z uint| z+x", f" v=f{k}(v)-x"))
        else:
            code.extend(("pub run(x uint) uint:", " v=x"))
        code.extend(f" v=leaf_{j}(v)" for j in range(leaves))
        code.append(" v")
        (source / f"{name}.qq").write_text("\n".join(code) + "\n")
    entry = source / "main.qq"
    code = ["import step", *(f"import {m}" for m in modules)]
    if tables:
        # Hashes in string data must not disqualify a small helper from local placement.
        label = "qqit_" + "#" * 65 + "7"
        # Names in the startup string must not pull unrelated helper bodies into the first unit.
        names = "".join(f"qqf_{i}." for i in range(32))
        # Startup alone fills a unit even before the bytes expand into an array initializer.
        banner = ("abc." * 73750)[:-len(names)] + names
        code.append(f'_label() str: "{label}"')
        code.append(f'mut _banner str = "{banner}"')
        code.append("""const K word[4] = [1,2,3,4]
_inc(x uint) uint: x+1
mut _fn fn(uint) uint = _inc
iface Acc:
 add(v uint) uint
struct Sum:
 total uint
Sum.add(v uint) uint:
 total+=v
 total
apply(a Acc,x uint) uint uses state:
 a.add(_fn(x))+(K[x&3] as uint)
main() uint uses io state:
 if _banner[1]=='s': return 13""")
    else:
        code.append("main() uint uses io:")
    code.append(" v=args_len()")
    code.extend(f" v={m}.run(v)" for m in modules)
    if tables:
        code.extend((" s=Sum{total=_label().len&15}", " apply(&s,step.bump(v)&255)&255"))
    else:
        code.append(" step.bump(v)&255")
    entry.write_text("\n".join(code) + "\n")
    return entry, step


def wrapper(path, clang):
    driver = shlex.quote(str(clang))
    path.write_text(f'''#!/bin/sh
set -eu
src=
obj=
out=
for arg do
    if [ "$out" = yes ]; then obj=$arg; out=; fi
    case "$arg" in
        */u[0-9]*.c) src=$arg ;;
        -o) out=yes ;;
    esac
done
if [ -z "$src" ]; then exec {driver} "$@"; fi
{driver} "$@"
cp -- "$src" "$QQ_CAPTURE/${{src##*/}}"
cp -- "$obj" "$QQ_CAPTURE/${{obj##*/}}"
if [ "${{src##*/}}" = u0.c ]; then
    cp -- "${{src%/*}}/qq_common.h" "$QQ_CAPTURE/qq_common.h"
fi
''')
    path.chmod(0o755)


def run_build(qq, std, root, entry, variant, expected):
    dest = root / variant
    dest.mkdir()
    binary = dest / "exe"
    settings = {"PATH": str(root) + os.pathsep + os.defpath, "HOME": str(root),
                "TMPDIR": str(root / "tmp"), "QQ_NO_CACHE": "1", "QQ_STD": str(std),
                "QQ_CLANG_JOBS": "2", "QQ_CAPTURE": str(dest), "LC_ALL": "C"}
    result = subprocess.run([qq, "build", "--release", "-t", "native", "-O1",
                             "-o", binary, entry], cwd=entry.parent, env=settings,
                            capture_output=True, timeout=90)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace"))
    actual = subprocess.run([binary], timeout=5).returncode
    expect(actual == expected, f"{variant} program returned {actual}, expected {expected}")
    return dest


def widen(source, group=3):
    # Widen a live constant without changing the function count or any declarations.
    part = source / f"group_{group:02}.qq"
    saved = part.stat()
    body = part.read_text()
    old = " v=x+60\n"
    expect(body.count(old) == 1, f"missing literal in {part.name}")
    part.write_text(body.replace(old, " v=x+1152921504606847037\n"))
    os.utime(part, ns=(saved.st_atime_ns, saved.st_mtime_ns))


def check(qq, clang, std, root):
    source = root / "project"
    source.mkdir()
    (root / "tmp").mkdir()
    entry, step = fixture(source, tables=True)
    wrapper(root / "clang", clang)
    before = run_build(qq, std, root, entry, "before", 191)
    shared = (before / "qq_common.h").read_bytes()
    expect(b"static inline qqt_str qqf_" in shared, "an interface prefix in a string prevented helper inlining")
    label = b'"qqit_'
    expect(label not in shared, "a hash in a string moved the helper into the shared header")
    uses = sum(label in p.read_bytes() for p in before.glob("u*.c"))
    expect(uses == 1, f"expected the label in just the calling unit, found it in {uses}")
    saved = step.stat()
    step.write_text(step.read_text().replace("x+1", "x+2"))
    os.utime(step, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    updated = step.stat()
    expect((updated.st_size, updated.st_mtime_ns) == (saved.st_size, saved.st_mtime_ns),
           "fixture edit changed the file size or modification time")
    after = run_build(qq, std, root, entry, "after", 193)
    check_link(clang, root, before, after, 193)

    widen(source)
    wider = run_build(qq, std, root, entry, "wider", 19)
    check_link(clang, root, after, wider, 19)

    # A change in the C spelling of a global initializer must not redistribute other functions.
    entry.write_text(entry.read_text().replace("abc.", "asm."))
    startup = run_build(qq, std, root, entry, "startup", 13)
    check_link(clang, root, wider, startup, 13)

    # Fewer source modules than translation units still permit stable placement.
    entry, _ = fixture(source, groups=8)
    narrow = run_build(qq, std, root, entry, "narrow", 181)
    widen(source, group=0)
    resized = run_build(qq, std, root, entry, "resized", 6)
    check_link(clang, root, narrow, resized, 6)


def check_link(clang, root, before, after, expected):
    shared = (before / "qq_common.h").read_bytes()
    expect(shared == (after / "qq_common.h").read_bytes(), "body edit changed the shared C11 header")
    expect(b"static inline" in shared, "optimized splitter emitted no inline declarations")

    sources = sorted(before.glob("u*.c"), key=lambda p: int(p.stem[1:]))
    units = {f"u{i}.c" for i in range(16)}
    for build in before, after:
        expect({p.name for p in build.glob("u*.c")} == units, f"{build.name} did not emit all 16 units")
    changed = [p.stem for p in sources if p.read_bytes() != (after / p.name).read_bytes()]
    expect(len(changed) == 1, f"expected only one changed translation unit, got {changed}")
    objects = []
    for src in sources:
        fresh = after / (src.stem + ".o")
        earlier = before / fresh.name
        if src.stem in changed:
            expect(fresh.read_bytes() != earlier.read_bytes(), "changed unit produced the same object")
            objects.append(fresh)
        else:
            expect(fresh.read_bytes() == earlier.read_bytes(), f"unchanged input produced a different {fresh.name}")
            objects.append(earlier)
    linked = root / "relinked"
    subprocess.run([clang, *objects, "-o", linked, "-lm"], check=True, timeout=30)
    expect(linked.read_bytes() == (after / "exe").read_bytes(), "reused objects changed the edited executable")
    expect(subprocess.run([linked], timeout=5).returncode == expected, "relinked program returned a different value")
    print(f"PASS {after.name} changed {changed[0]}.c and relinking {len(sources) - 1} objects was byte-identical")


def check_reporters(qq, std, root):
    from test_mod_cache_bundle import supported
    if not supported():
        return
    source = root / "checks"
    source.mkdir()
    entry, step = fixture(source)
    program = entry.read_text().replace(" step.bump(v)&255", " a uint[2]=[17,91]\n a[step.pick(v-v,3)]")
    entry.write_text(program)
    cache = root / "cache"
    app = root / "app"

    def records():
        return {p: p.stat().st_mtime_ns for p in cache.rglob("*.gco")}

    def compare(status, message=b"", stdout=b""):
        command = [qq, "build", "--release", "-t", "native", "-O1", "-o", app, entry]
        settings = dict(PATH="/usr/bin:/bin", QQ_STD=str(std), HOME=str(root), TMPDIR=str(root / "tmp"),
                        LC_ALL="C", QQ_CACHE_DIR=str(cache), QQ_CLANG_JOBS="2")
        for mode in ({}, {"QQ_NO_CACHE": "1"}):
            result = subprocess.run(command, cwd=source, env={**settings, **mode}, capture_output=True, timeout=90)
            expect(not (result.returncode or result.stdout or result.stderr), result)
            run = subprocess.run([app], capture_output=True, timeout=5)
            expect((run.returncode, run.stdout, run.stderr) == (status, stdout, message), run)
            if mode:
                expect(app.read_bytes() == saved and records() == warm, "fresh reporter build differed")
            else:
                saved, warm = app.read_bytes(), records()
        return warm

    pick = "pub pick(n,next uint) uint: n\n"
    step.write_text(pick)
    initial = compare(17)
    expect(len(initial) == 15, "only the primary reporter unit should use system headers")
    step.write_text(pick.replace(": n", ": next"))
    line = len(program.splitlines())
    changed = compare(1, f"qq trap 0x05 (bounds) at main.qq:{line}\n".encode())
    expect(changed.items() > initial.items() and len(changed) == 16, "private edit lost unrelated units")
    step.write_text(pick)
    expect(compare(17) == changed, "reverting the edit rebuilt a secondary unit")
    step.write_text(pick.replace(": n", ": 1/n"))
    divided = compare(1, b"qq trap 0x10 (div0) at step.qq:1\n")
    expect(divided.items() > changed.items() and len(divided) == len(changed) + 15, "new division helpers lost units")
    step.write_text("\n" + step.read_text())
    expect(compare(1, b"qq trap 0x10 (div0) at step.qq:2\n") == divided, "a line edit lost secondary units")
    entry.write_text(program.replace(" v=args_len()", " print_u(42)\n v=args_len()"))
    expect(compare(1, b"qq trap 0x10 (div0) at step.qq:2\n", b"42\n") == divided, "cached a printing unit")
    print("PASS 15 secondary objects, private edit, current bounds and division reports, output fallback")


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=root / "bin" / "qq")
    parser.add_argument("--std", type=Path, default=root / "std")
    args = parser.parse_args()
    clang = shutil.which("clang")
    if not sys.platform.startswith("linux") or clang is None:
        print("SKIP requires Linux and Clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq-c11-inline-") as folder:
        check(args.qq.resolve(), Path(clang).absolute(), args.std.resolve(), Path(folder))
        check_reporters(args.qq.resolve(), args.std.resolve(), Path(folder))


if __name__ == "__main__":
    main()
