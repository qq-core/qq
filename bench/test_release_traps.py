#!/usr/bin/env python3
"""Keep optimized failure sites distinct through inlining, folding and direct linking."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux")
SOURCE = """import helper
first(s str,i uint) uint:
 s[i] as uint
second(s str,i uint) uint:
 s[i] as uint
read(s str,i uint) uint uses panic:
 if i==2: return first(s,i)
 if i==3: return second(s,i)
 if i==4: return s[1..i].len
 if i==5: return s[i..1].len
 if i==6: assert(i==1)
 if i==7: return 1/(i-7)
 if i==8: trap()
 if i==9: return helper.read(s,i)
 if i==10: return helper.check(i)
 if i==11: return helper.check(i)
 s[i] as uint
main() uses io panic:
 print_u(read("ok",args_len()))
"""
# A large line number in a second file exercises both independent offset widths.
HELPER = "\n" * 65534 + """read(s str,i uint) uint:
 s[i] as uint
check(n uint) uint req n!=10 ens n!=11:
 n
"""
FAILURES = (
    (5, "bounds", "main.qq:3"),
    (5, "bounds", "main.qq:5"),
    (5, "bounds", "main.qq:9"),
    (5, "bounds", "main.qq:10"),
    (1, "assert", "main.qq:11"),
    (16, "div0", "main.qq:12"),
    (4, "trap", "main.qq:13"),
    (5, "bounds", "helper.qq:65536"),
    (2, "req", "helper.qq:65537"),
    (3, "ens", "helper.qq:65537"),
    (5, "bounds", "main.qq:17"),
)


def run(*args, check=True):
    return subprocess.run(args, check=check, timeout=45, capture_output=True)


def exercise(exe, runner, stripped, c11):
    ok = run(*runner, exe)
    assert (ok.stdout, ok.stderr) == (b"107\n", b""), ok
    for n, (code, reason, label) in enumerate(FAILURES, 1):
        result = run(*runner, exe, *(["x"] * n), check=False)
        expected = f"qq trap 0x{code:02x} ({reason}) at {label}\n"
        if stripped:
            expected = f"qq trap 0x{code:x}\n" if c11 else f"qq trap 0x{code:02x}\n"
        assert (result.returncode, result.stdout, result.stderr) == (1, b"", expected.encode()), (expected, result)


def check_target(qq, src, target, compilers):
    exe = src.parent / target
    c11 = target == "c11"
    runner = () if c11 else direct_runner(target, ROOT)
    for stripped in (False, True):
        out = exe.with_suffix(".c") if c11 else exe
        cmd = [qq, "build", "-t", target, "--release", "-o", out, src]
        if stripped:
            cmd.append("--strip-traps")
        run(*cmd)
        data = out.read_bytes()
        assert os.fsencode(src.parent) not in data, target
        assert (b"helper.qq" in data) != stripped, target
        if c11:
            assert (b" qq_sites[]=" in data) != stripped
            assert b"qq_here" not in data and b"qq_top" not in data
            for cc in compilers:
                run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
                exercise(exe, runner, stripped, True)
        else:
            receipt = exe.with_suffix(".json")
            run(*cmd, "--verify-output", "--receipt", receipt)
            assert data == exe.read_bytes(), target
            info = json.loads(receipt.read_text())
            assert info["backend_verified"] and info["artifact_sha256"] == hashlib.sha256(data).hexdigest()
            if runner is not None:
                exercise(exe, runner, stripped, False)
    host = " ".join(compilers) if c11 else (" ".join(runner) or "native") if runner is not None else "build only"
    print(f"PASS {target} release and stripped traps ({host})")


def check_optimized_sites(qq, src):
    # The search and combined store can bypass ordinary expression lowering.
    # Neither check should inherit the preceding statement or function line.
    src.write_text("""import str
probe(s str,start uint,ch byte) uint:
 if off=str.index_of_byte(
  s[start..],ch): return off+1
 return 0
put(a []byte,i,v uint):
 a[i]=v as byte
 a[i+1]=(v>>8) as byte
 a[i+2]=(v>>16) as byte
 a[i+3]=(v>>24) as byte
 return
main() uses io:
 if args_len()==1: print_u(probe("a",args_len()+5,32))
 a byte[4]
 put(a[..],args_len(),11)
 print_u(a[0] as uint)
""")
    for target in TARGETS:
        exe = src.parent / target
        run(qq, "build", "--release", "--verify-output", "-t", target, "-o", exe, src)
        runner = direct_runner(target, ROOT)
        if runner is None:
            continue
        for count, line in ((1, 4), (4, 7)):
            r = run(*runner, exe, *(["x"] * (count - 1)), check=False)
            expected = f"qq trap 0x05 (bounds) at main.qq:{line}\n"
            assert (r.returncode, r.stdout, r.stderr) == (1, b"", expected.encode()), (target, r)


def check_foreign_name(qq, src, compilers):
    # The reporter and an external function with its C name must remain distinct.
    src.write_text("""extern "qq_fail" invoke(x uint) uint
main() uses io:
 assert(args_len()<3)
 print_u(trust {invoke(0)})
""")
    generated = src.with_suffix(".c")
    foreign = src.with_name("provider.c")
    foreign.write_text("#include <stdint.h>\nuint64_t qq_fail(uint64_t x){return x+37;}\n")
    run(qq, "build", "-t", "c11", "--release", "-o", generated, src)
    exe = src.with_name("foreign")
    for cc in compilers:
        run(cc, "-std=c11", "-O3", "-pedantic-errors", generated, foreign, "-o", exe)
        ok = run(exe)
        assert (ok.stdout, ok.stderr) == (b"37\n", b""), ok
        error = run(exe, "a", "b", check=False)
        assert (error.returncode, error.stderr) == (1, b"qq trap 0x01 (assert) at main.qq:3\n"), error


def check_no_traps(qq, src):
    # This two-call recursion can move the frame setup below its base case.
    # Even activating location tracking must preserve that optimization.
    src.write_text("""fib(n uint) uint:
 if n<2: return n
 fib(n-1)+fib(n-2)
main() uses io:
 print_u(fib(args_len()))
""")
    for target in (*TARGETS, "c11"):
        out = src.parent / target
        cmd = [qq, "build", "-t", target, "--release", "-o", out, src]
        run(*cmd)
        data = out.read_bytes()
        run(*cmd, "--strip-traps")
        assert out.read_bytes() == data and b"qq_fail(" not in data, target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    compilers = [cc for cc in ("gcc", "clang") if shutil.which(cc)] or ["cc"]
    with tempfile.TemporaryDirectory(prefix="qq_release_traps_") as work:
        src = Path(work) / "main.qq"
        src.write_text(SOURCE)
        src.with_name("helper.qq").write_text(HELPER)
        for target in (*TARGETS, "c11"):
            check_target(args.qq.resolve(), src, target, compilers)
        check_optimized_sites(args.qq.resolve(), src)
        check_foreign_name(args.qq.resolve(), src, compilers)
        check_no_traps(args.qq.resolve(), src)


if __name__ == "__main__":
    main()
