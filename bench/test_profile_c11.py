#!/usr/bin/env python3
"""Check optimized native C11 call frames across a bundled C callback and a tail call."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """extern bridge(next fn(uint) uint,x uint) uint
leaf(x uint) uint: x*7+5
middle(x uint) uint: trust {bridge(leaf,x)}
outer(x uint) uint: trust {bridge(middle,x)+4}
main() uses io:
 n=args_len()
 y=outer(n)
 assert(n<=3)
 print_u(trust {identity(y)})
extern "qq_trap" identity(x uint) uint
"""
# The external name also appears in the generated runtime when a check survives.
BRIDGE = """#include <stdint.h>
uint64_t qq_trap(uint64_t x) { return x; }
uint64_t bridge(uint64_t (*fn)(uint64_t), uint64_t x) { return fn(x)+1; }
"""
COMPACT = "qq trap 0x01 (assert) at probe.qq:8\n"
TRACE = "qq trap 0x01 (assert)\n  in main (probe.qq:8)\n"


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check_nested_sdk_paths(qq, root, clang):
    root = root.resolve()
    project, sdk = root / "sources", root / "vendor"
    local = project / "std/left/worker.qq"
    local.parent.mkdir(parents=True)
    local.write_text("local_walk(n uint) uint: n+10\n")
    for dirname, factor in (("left", 1), ("right", 3)):
        directory = sdk / dirname
        directory.mkdir(parents=True)
        (directory / "worker.qq").write_text(
            "walk(n uint) uint:\n assert(n<3)\n if n==0: return 0\n"
            f" walk(n-1)+{factor}*n\n"
        )
    (sdk / "debug_sdk_bridge.qq").write_text(
        "import std/left/worker as left\nimport std/right/worker as right\n"
        "walk_left(n uint) uint: left.walk(n)\nwalk_right(n uint) uint: right.walk(n)\n"
    )
    imports = "import debug_sdk_bridge as bridge\n"
    body = "main() uses io:\n print_u(bridge.walk_left(args_len()))\n print_u(bridge.walk_right(args_len()))\n"
    src, generated = project / "sdk.qq", project / "sdk.c"
    settings = dict(os.environ, QQ_STD=str(sdk), QQ_CLANG=clang, QQ_NO_CACHE="1")
    for collide in (False, True):
        extra = 'import "./std/left/worker" as local\n' if collide else ""
        src.write_text(imports + extra + body + (" print_u(local.local_walk(args_len()))\n" if collide else ""))
        subprocess.run([qq, "build", "-t", "c11", "--profile", "-o", generated, src.name],
                       cwd=project, env=settings, check=True, timeout=60)
        labels = set(re.findall(r'^#line \d+ "([^"]+)"$', generated.read_text(), re.M))
        left = str(sdk / "left/worker.qq") if collide else "std/left/worker.qq"
        require({left, "std/right/worker.qq"} <= labels and "std/worker.qq" not in labels, labels)
        if collide:
            require("./std/left/worker.qq" in labels, labels)
    exe = project / "probe"
    subprocess.run([qq, "build", "-t", "native", "-g", "-o", exe, src.name],
                   cwd=project, env=settings, check=True, timeout=60)
    output = subprocess.check_output([exe], timeout=10)
    require(output == b"1\n3\n11\n", output)
    failed = subprocess.run([exe, "x", "y"], capture_output=True, text=True, timeout=10)
    require(failed.returncode == 1 and "in walk (std/worker.qq:2)" in failed.stderr, failed)
    print("PASS C11 nested SDK paths and unchanged debug trap labels")


def backtrace(exe, stop, args=""):
    if not shutil.which("gdb"):
        print("SKIP C11 unwind, gdb unavailable")
        return
    cmd = ["gdb", "-nx", "-q", "-batch", "-ex", "set debuginfod enabled off",
           "-ex", f"break {stop}", "-ex", f"run {args}", "-ex", "bt", exe]
    result = subprocess.run(cmd, cwd=exe.parent, text=True, capture_output=True, timeout=20)
    if "ptrace: Operation not permitted" in result.stderr:
        print("SKIP C11 unwind, ptrace unavailable")
        return
    frames = [s for s in result.stdout.splitlines() if s.startswith("#")]
    require(result.returncode == 0 and frames, result)
    return frames


def check_unwind(exe):
    if not sys.platform.startswith("linux"):
        return
    if shutil.which("nm") and shutil.which("addr2line"):
        symbols = subprocess.check_output(["nm", "-a", exe], text=True, timeout=10)
        leaf = re.search(r"(?m)^([0-9a-fA-F]+) [tT] \.qq\.leaf\.", symbols)
        require(leaf, symbols)
        where = subprocess.check_output(["addr2line", "-e", exe, leaf[1]], text=True, timeout=10)
        require("probe.qq:2" in where, where)
    frames = backtrace(exe, "probe.qq:2")
    if not frames:
        return
    require(len(frames) >= 5, frames)
    for frame, site in zip(frames, ("probe.qq:2", "bridge.c:", "probe.qq:3", "bridge.c:", "probe.qq:4")):
        require(site in frame, frames)
    print("PASS mixed qq and C callback unwind")


def check_guard_breakpoints(qq, root, settings, src, exe):
    if not shutil.which("readelf"):
        return
    gdb = shutil.which("gdb")
    # Leave room for any generated lines after the declaration to avoid a false match.
    line = 15
    prefix = "probe(n uint) uses io:\n values=[17,23,37]\n" + "\n" * (line - 3)
    for expr in ("values[n]", "values[..n].len", "values[0]/(n-5)"):
        src.write_text(prefix + f" print_u({expr})\n\nmain() uses io:\n probe(args_len())\n")
        for flags in (["--profile"], ["--release", "-g", "--strip-traps"], ["--profile", "--strip-traps"]):
            cmd = [qq, "build", "-t", "native", *flags, "-o", exe, src.relative_to(root)]
            subprocess.run(cmd, cwd=root, env=settings, check=True, timeout=60)
            rows = subprocess.check_output(["readelf", "--debug-dump=decodedline", exe], text=True, timeout=15)
            require(re.search(rf"(?m)^{re.escape(src.name)}\s+{line}\s+", rows), (expr, flags, rows))
            if gdb:
                frames = backtrace(exe, f"{src.name}:{line}", "a b c d")
                if frames:
                    require(frames[0].endswith(f"{src.name}:{line}"), (expr, flags, frames))
    print("PASS optimized C11 source breakpoints on inlined checks")


def check_locations(qq, root, settings):
    src = root / "src/checks.qq"
    exe = root / "checks"
    # A successful inner check must leave the failed predicate and initializer at their own locations.
    src.write_text("""probe(s str) uint req (s.len>0&&
 s[0]==0):
 1
mut x=(1+
 probe("a"))
main() uses io state:
 print_u(x)
""")
    cmd = [qq, "build", "-t", "native", "-o", exe, "src/checks.qq"]
    subprocess.run([*cmd, "--release", "-g"], cwd=root, env=settings, check=True, timeout=60)
    err = subprocess.run([exe], text=True, capture_output=True, timeout=10)
    expected = "qq trap 0x02 (req)\n  in probe (checks.qq:1)\n  in <init> (checks.qq:5)\n"
    require((err.returncode, err.stdout, err.stderr) == (1, "", expected), err)
    if not sys.platform.startswith("linux"):
        return
    check_guard_breakpoints(qq, root, settings, src, exe)
    # A checked expression can reach a callback macro. Directives in an argument are undefined in C11.
    src.write_text("""read(x uint) uint: x+11
main() uses io:
 n=args_len()
 f fn(uint) uint=read
 assert(n==1||
  10/(n-1)==10)
 print_u(f(
  100/n))
""")
    data = root / "checks.c"
    subprocess.run([qq, "build", "-t", "c11", "--profile", "-o", data, src], cwd=root, env=settings,
                   check=True, timeout=60)
    subprocess.run([settings["QQ_CLANG"], "-std=c11", "-pedantic-errors", "-O3", data, "-o", exe],
                   cwd=root, check=True, timeout=60)
    output = subprocess.check_output([exe], timeout=10)
    require(output == b"111\n", output)
    # Stop inside the reporter so the test covers the actual failing call after optimization.
    src.write_text("""main() uses io:
 n=args_len()
 if n==1: print_u("z"[n] as uint)
 elif n==2: print_u("z"[..n].len)
 else: print_u(
  4/(n-3))
""")
    subprocess.run([*cmd, "--profile"], cwd=root, env=settings, check=True, timeout=60)
    for args, line in (("", 3), ("a", 4), ("a b", 6)):
        frames = backtrace(exe, ".qq.fail", args)
        if not frames:
            return
        site = next((frame for frame in frames if "checks.qq:" in frame), "")
        require(re.search(rf"checks\.qq:{line}\b", site), frames)
    print("PASS optimized native check locations and nested initializer frames")


def library(qq, root, settings):
    if not sys.platform.startswith("linux"):
        return
    src = root / "src/exported.qq"
    src.write_text("checked(x uint) uint:\n assert(x!=0)\n x+7\n")
    lib = root / "libchecked.so"
    call = ("import ctypes,sys\n"
            "fn=ctypes.CDLL(sys.argv[1]).checked\n"
            "fn.argtypes=[ctypes.c_uint64]\n"
            "fn.restype=ctypes.c_uint64\n"
            "print(fn(int(sys.argv[2])))")
    for flags, message in (
        (["--profile"], "qq trap 0x01 (assert) at exported.qq:2\n"),
        (["--profile", "--strip-traps"], "qq trap 0x1\n"),
        (["--release", "-g"], "qq trap 0x01 (assert)\n  in checked (exported.qq:2)\n"),
    ):
        cmd = [qq, "build", "-t", "so", *flags, "-o", lib, src]
        subprocess.run(cmd, cwd=root, env=settings, check=True, timeout=60)
        if shutil.which("readelf"):
            lines = subprocess.check_output(["readelf", "--debug-dump=decodedline", lib], text=True, timeout=15)
            require(re.search(r"exported\.qq\s+2\s+", lines), (flags, lines))
        probe = [sys.executable, "-c", call, lib]
        output = subprocess.check_output([*probe, "2"], timeout=10)
        require(output == b"9\n", (flags, output))
        err = subprocess.run([*probe, "0"], capture_output=True, text=True, timeout=10)
        require((err.returncode, err.stderr) == (1, message), (flags, err))
    print("PASS optimized shared library locations and exported C names")


def check_entry_location(qq, root, settings):
    if not sys.platform.startswith("linux") or not shutil.which("readelf"):
        return
    src = root / "src/startup.qq"
    src.write_text("main() uses io: print_u(args_len()+1)\n")
    exe = root / "startup"
    for flags in (["--profile"], ["--release", "-g"]):
        cmd = [qq, "build", "-t", "native", *flags, "-o", exe, src]
        subprocess.run(cmd, cwd=root, env=settings, check=True, timeout=60)
        rows = subprocess.check_output(["readelf", "--debug-dump=decodedline", exe], text=True, timeout=15)
        user_lines = set(re.findall(r"(?m)^startup\.qq\s+(\d+)\s+", rows))
        require(user_lines == {"1"}, (flags, user_lines, rows))
        frames = backtrace(exe, "startup.qq:1")
        if frames:
            require(frames[0].endswith("startup.qq:1"), (flags, frames))
    print("PASS native C11 startup does not claim user source lines")


def check_initializer_rows(qq, root, settings):
    if not sys.platform.startswith("linux") or not shutil.which("readelf"):
        return
    src, exe = root / "src/initializer.qq", root / "initializer"
    src.write_text("""extern bridge(next fn(uint) uint,x uint) uint
step(n uint) uint: n*2+1

mut count=trust {bridge(step,2)+bridge(step,3)}

main() uses io state: print_u(count)
""")
    for flags in (["--profile"], ["--release", "-g"]):
        cmd = [qq, "build", "-t", "native", *flags, "-o", exe, src.relative_to(root)]
        subprocess.run(cmd, cwd=root, env=settings, check=True, timeout=60)
        output = subprocess.check_output([exe], timeout=10)
        rows = subprocess.check_output(["readelf", "--debug-dump=decodedline", exe], text=True, timeout=15)
        lines = set(re.findall(r"(?m)^initializer\.qq\s+(\d+)\s+", rows))
        require(output == b"14\n" and "4" in lines and "5" not in lines, (flags, output, lines))
    print("PASS optimized C11 global initializer source rows")


def check_capture_rows(qq, root, settings):
    gcc = shutil.which("gcc")
    if not sys.platform.startswith("linux") or not gcc or not shutil.which("readelf"):
        return
    src, generated, exe = root / "src/capture_rows.qq", root / "capture_rows.c", root / "capture_rows"
    src.write_text("""import std/io
import std/os
main() int uses io alloc:
 use res=os.capture(["/bin/echo","row"]) !_: return 2
 io.print(res.stdout.as_str())
 return res.code
""")
    sdk = (Path(settings["QQ_STD"]) / "os.qq").read_text().splitlines()
    declaration, = (i for i, text in enumerate(sdk, 1) if text.startswith("_capture_proc("))
    for flags in (["--profile"], ["--release", "-g"]):
        cmd = [qq, "build", "-t", "c11", *flags, "-o", generated, src.relative_to(root)]
        subprocess.run(cmd, cwd=root, env=settings, check=True, timeout=60)
        subprocess.run([gcc, "-std=c11", "-O2", "-g", "-fno-omit-frame-pointer", generated, "-o", exe],
                       cwd=root, env=settings, check=True, timeout=60)
        output = subprocess.check_output([exe], timeout=10)
        rows = subprocess.check_output(["readelf", "--debug-dump=decodedline", exe], text=True, timeout=15)
        lines = {int(line) for line in re.findall(r"(?m)^os\.qq\s+(\d+)\s+", rows)}
        require(output == b"row\n" and declaration in lines and declaration + 1 not in lines,
                (flags, output, declaration, lines))
    print("PASS optimized GCC capture wrapper source rows")


def check_profile_source_rows(qq, root, settings):
    src, generated = root / "src/profile_rows.qq", root / "profile_rows.c"
    src.write_text("""filtered(n uint) uint:
 total=0
 for i..n if (i&1)!=0:
  total+=i*3
 total

count(data const *byte,n uint) uint uses mem:
 total=0
 trust:
  for i..n:
   if data[i]=='a': total++
 total

scan(data str,n uint) uint:
 i=0
 while i<n&&data[i]!='x': i++
 i

main() uses io mem:
 print_u(filtered(args_len()+1))
 if args_len()<2: return
 data=arg(1)
 print_u(trust {count(data.ptr,data.len)})
 print_u(scan(data,data.len))
""")
    subprocess.run([qq, "build", "-t", "c11", "--profile", "-o", generated, src.relative_to(root)],
                   cwd=root, env=settings, check=True, timeout=60)
    for flags in ([], ["-ffreestanding"]):
        c = subprocess.check_output([settings["QQ_CLANG"], "-std=c11", "-E", *flags, generated],
                                    cwd=root, env=settings, text=True, timeout=20)
        observed = {token: [] for token in ("continue;", "while(", "__builtin_memchr(p,120,")}
        file, line = "", 0
        for text in c.splitlines():
            if marker := re.fullmatch(r'# (\d+) "([^"]+)"(?: \d+)*', text):
                file, line = Path(marker[2]).name, int(marker[1])
                continue
            if file == src.name:
                for token, rows in observed.items():
                    if token in text:
                        rows.append(line)
            line += 1
        expected = {"continue;": [3], "while(": [10, 16], "__builtin_memchr(p,120,": [] if flags else [16]}
        require(observed == expected, (flags, expected, observed))
    print("PASS optimized C11 filter, byte count and scan source rows")


def suite(qq, root, clang):
    (root / "qq.toml").write_text('name = "profile"\nversion = "0.1.0"\n[link]\nc_sources = ["bridge.c"]\n')
    (root / "bridge.c").write_text(BRIDGE)
    (root / "src").mkdir()
    (root / "src/probe.qq").write_text(SOURCE)
    shim = root / "clang"
    shim.write_text('#!/bin/sh\nprintf "%s\\n" CALL "$@" >> "$QQ_LOG"\nexec "$QQ_CLANG" "$@"\n')
    shim.chmod(0o755)
    log = root / "flags"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CLANG=clang, QQ_LOG=str(log),
                    QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                    PATH=str(root) + os.pathsep + os.environ["PATH"])
    exe = root / "probe"
    for flags, opt, diagnostic in (
        (["--release"], "-O3", COMPACT),
        (["-g"], "-O2", TRACE),
        (["-O0", "-g"], "-O0", TRACE),
        (["--release", "-g"], "-O3", TRACE),
        (["--profile"], "-O3", COMPACT),
        (["--profile", "-g"], "-O3", TRACE),
        (["--profile", "-O1"], "-O1", COMPACT),
        (["--strip-traps", "-g"], "-O2", "qq trap 0x1\n"),
    ):
        log.write_text("")
        cmd = [qq, "build", "-t", "native", *flags, "-o", exe, "src/probe.qq"]
        built = subprocess.run(cmd, cwd=root, env=settings, capture_output=True, text=True, timeout=60)
        require(built.returncode == 0, built)
        # Bundled C and generated C must agree on optimizations, frame pointers and line information.
        calls = [s.splitlines() for s in log.read_text().split("CALL\n") if "-std=c11\n" in s]
        require(len(calls) == 2, (flags, calls))
        symbols = "-g" in flags or "--profile" in flags
        for args in calls:
            require([a for a in args if a.startswith("-O")] == [opt], (flags, args))
            require("-fno-omit-frame-pointer" in args, (flags, args))
            require(("-g" in args) == symbols, (flags, args))
            leaf = "-mno-omit-leaf-frame-pointer" if symbols else "-momit-leaf-frame-pointer"
            require(leaf in args, (flags, args))
            require(("-fno-optimize-sibling-calls" in args) == symbols, (flags, args))
        ok = subprocess.run([exe], capture_output=True, text=True, timeout=10)
        require((ok.returncode, ok.stdout, ok.stderr) == (0, "18\n", ""), ok)
        fail = subprocess.run([exe, "a", "b", "c"], capture_output=True, text=True, timeout=10)
        require((fail.returncode, fail.stdout, fail.stderr) == (1, "", diagnostic), (flags, fail))
        if symbols and sys.platform.startswith("linux") and shutil.which("readelf"):
            lines = subprocess.check_output(["readelf", "--debug-dump=decodedline", exe], text=True, timeout=15)
            require(re.search(r"probe\.qq\s+2\s+", lines) and "bridge.c" in lines, (flags, lines))
        if symbols:
            data = exe.read_bytes()
            require(b".qq.leaf." in data and b".qq.middle." in data, (flags, exe))
            if flags == ["--profile"]:
                check_unwind(exe)
    print("PASS optimized C11 frame flags, symbols and trap diagnostics")
    check_locations(qq, root, settings)
    check_entry_location(qq, root, settings)
    check_initializer_rows(qq, root, settings)
    check_capture_rows(qq, root, settings)
    check_profile_source_rows(qq, root, settings)
    library(qq, root, settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    clang = shutil.which("clang")
    if os.name != "posix" or not clang:
        print("SKIP C11 profile flags, requires POSIX and clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq_profile_") as temp:
        suite(args.qq.resolve(), Path(temp), clang)
        check_nested_sdk_paths(args.qq.resolve(), Path(temp), clang)


if __name__ == "__main__":
    main()
