#!/usr/bin/env python3
"""Keep optimized failure sites distinct through inlining, folding and direct linking."""

import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

from c11_trap_sites import check_invalid_table, check_reason_counts, reason_counts, user_checks
from direct_host import direct_runner
from release_trap_checks import build_release, check_direct_layout, expect, require, run
from release_trap_checks import direct_rodata as direct_rodata
from verify_receipts import check_test_report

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
 n=args_len()
 if n>12:
  indices=[1,1]
  i=if n<17: 9 else: 1
  d=if n<17: 0 else: 3
  match (n-13)&3:
   0: print_u(put_int(indices[..],i,d))
   1: print_u(add_int(indices[..],i,d))
   2: print_f(put_float(indices[..],i,d))
   _: print_f(add_float(indices[..],i,d))
  return
 print_u(read("ok",n))
put_int(indices const []uint,i,d uint) uint:
 a=[18,5]
 a[indices[i]&1]=21/d
 a[1]
add_int(indices const []uint,i,d uint) uint:
 a=[18,5]
 a[indices[i]&1]+=21/d
 a[1]
put_float(indices const []uint,i,d uint) f64:
 a=[2.5,1.5]
 a[indices[i]&1]=(21/d) as f64
 a[1]
add_float(indices const []uint,i,d uint) f64:
 a=[2.5,1.5]
 a[indices[i]&1]+=(21/d) as f64
 a[1]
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
    # The mask proves the outer index fits. The inner index must still run first.
    (5, "bounds", "main.qq:33"),
    (5, "bounds", "main.qq:37"),
    (5, "bounds", "main.qq:41"),
    (5, "bounds", "main.qq:45"),
)


def exercise(exe, runner, stripped, c11):
    ok = run(*runner, exe)
    expect(ok, b"107\n")
    for n, (code, reason, label) in enumerate(FAILURES, 1):
        result = run(*runner, exe, *(["x"] * n), check=False)
        expected = f"qq trap 0x{code:02x} ({reason}) at {label}\n"
        if stripped:
            expected = f"qq trap 0x{code:x}\n" if c11 else f"qq trap 0x{code:02x}\n"
        expect(result, trap=expected.encode())
    for n, expected in enumerate((b"7\n", b"12\n", b"7\n", b"8.5\n"), len(FAILURES) + 1):
        ok = run(*runner, exe, *(["x"] * n))
        expect(ok, expected)


def check_target(qq, src, target, compilers):
    exe = src.parent / target
    c11 = target == "c11"
    runner = () if c11 else direct_runner(target, ROOT)
    for stripped in (False, True):
        out = exe.with_suffix(".c") if c11 else exe
        flags = ("--strip-traps",) if stripped else ()
        run(qq, "build", "--release", "-t", target, "-o", out, src, *flags)
        data = out.read_bytes()
        require(os.fsencode(src.parent) not in data, target)
        require((b"helper.qq" in data) != stripped, target)
        if c11:
            reasons = set(reason_counts(data.decode()))
            expected = set() if stripped else {code for code, _, _ in FAILURES}
            if reasons != expected:
                raise AssertionError((reasons, expected))
            require((b" qq_sites[]=" in data) != stripped, "C11 trap table")
            require(b"qq_here" not in data and b"qq_top" not in data, "debug frames in release")
            for cc in compilers:
                run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
                exercise(exe, runner, stripped, True)
        else:
            check_direct_layout(data, stripped, FAILURES)
            checked = build_release(qq, target, exe, src, *flags)
            require(checked == data, target)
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
main() uses io alloc:
 if args_len()==1: print_u(probe("a",args_len()+5,32))
 if args_len()==2:
  use b=str.buf_from("a")
  b.extend_from_within(args_len(),args_len())
  return
 a byte[4]
 put(a[..],args_len(),11)
 print_u(a[0] as uint)
""")
    for target in TARGETS:
        exe = src.parent / target
        build_release(qq, target, exe, src)
        runner = direct_runner(target, ROOT)
        if runner is None:
            continue
        for count, line in ((1, 4), (4, 7)):
            r = run(*runner, exe, *(["x"] * (count - 1)), check=False)
            expected = f"qq trap 0x05 (bounds) at main.qq:{line}\n"
            expect(r, trap=expected.encode())
        # An empty range must still start at or before the end of the buffer.
        r = run(*runner, exe, "x", check=False)
        require((r.returncode, r.stdout) == (1, b""), (target, r))
        require(re.fullmatch(rb"qq trap 0x01 \(assert\) at (?:std/)?str\.qq:\d+\n", r.stderr), (target, r))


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
        expect(ok, b"37\n")
        error = run(exe, "a", "b", check=False)
        expect(error, trap=b"qq trap 0x01 (assert) at main.qq:3\n")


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
        data = build_release(qq, target, out, src)
        stripped = build_release(qq, target, out, src, "--strip-traps")
        require(stripped == data and b"qq_fail(" not in data, target)


def check_c11_calls(qq, src):
    # Comment markers in separate strings must leave the checks between them visible.
    src.write_text(r"""pub pick(s str,i uint) uint uses io req s.len!=13 ens ret<127:
 puts("qq_trap(2) qq_trap(3) \" qq_idx( qq_sl_len( qq_udiv( qq_sdiv( qq_urem( qq_srem( /* \\")
 result=(s[i..][0] as uint)/i
 puts("*/")
 result
sample(s str,i uint) uint uses io: pick(s,i)
main() uses io:
 f=sample
 print_u(f("hello",args_len()))
""")
    out = src.with_suffix(".c")
    for flags in ([], ["--strip-traps"]):
        run(qq, "build", "--release", "-t", "c11", *flags, "-o", out, src)
        data = out.read_text()
        counts = user_checks(data)
        if "qq_trap(2) qq_trap(3)" not in data or counts != dict(req=1, ens=1, idx=1, slice=1, div=1):
            raise AssertionError((flags, counts))


def check_qualified_locations(qq, src, compilers):
    # The two complete relative paths must survive while the other suffixes grow.
    paths = (
        "worker", "shared/worker", "one/shared/worker", "two/shared/worker", "other/worker",
        "other/unique",
    )
    checkouts = [src.parent / name for name in ("checkout_alpha", "checkout_beta")]
    imports = []
    body = ["main() uses io:", " i=args_len()"]
    for i, name in enumerate(paths):
        imports.append(f"import {name} as m{i}")
        body.append(f' if i=={i + 1}: print_u(m{i}.read("a",i))')
        for root in checkouts:
            path = root / (name + ".qq")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("read(s str,i uint) uint:\n s[i] as uint\n")
    body.append(f' if i=={len(paths) + 1}: print_u("a"[i] as uint)')
    for root in checkouts:
        (root / src.name).write_text("\n".join(imports + body) + "\n")

    def check(exe, runner):
        for i, name in enumerate((*paths, src.stem)):
            result = run(*runner, exe, *(["x"] * i), check=False)
            label = "unique" if name == "other/unique" else name
            line = len(imports) + len(body) if name == src.stem else 2
            expected = f"qq trap 0x05 (bounds) at {label}.qq:{line}\n".encode()
            expect(result, trap=expected)

    for target in (*TARGETS, "c11"):
        exe = src.parent / target
        out = exe.with_suffix(".c") if target == "c11" else exe
        expected = None
        for root in checkouts:
            inputs = (
                (src.name, root),
                (str(root / src.name), src.parent),
                (f"{root.name}//./{src.name}", src.parent),
            )
            if root.drive:
                inputs += ((root.drive + src.name, root),)
            for name, cwd in inputs:
                data = build_release(qq, target, out, name, cwd=cwd)
                require(all(os.fsencode(r.name) not in data for r in checkouts), (target, name))
                if expected is None:
                    expected = data
                require(data == expected, (target, name))
        if target == "c11":
            for cc in compilers:
                run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
                check(exe, ())
        else:
            runner = direct_runner(target, ROOT)
            if runner is not None:
                check(exe, runner)


def check_multi_root_locations(qq, src, compilers):
    # Identical relative paths under separate explicit roots need distinct labels.
    root = src.parent / "entry_root"
    extra = src.parent / "extra_root"
    for folder, name in ((root, "first"), (extra, "second")):
        (folder / "nested").mkdir(parents=True)
        (folder / "nested/worker.qq").write_text("read(s str,i uint) uint:\n s[i] as uint\n")
        (folder / f"{name}.qq").write_text('import nested/worker\nrun(i uint) uint: worker.read("a",i)\n')
    main = root / "entry.qq"
    main.write_text("""import first
import second
main() uses io:
 i=args_len()
 if i==1: print_u(first.run(i))
 if i==2: print_u(second.run(i))
""")
    def check(exe, runner):
        labels = set()
        for args in ((), ("x",)):
            r = run(*runner, exe, *args, check=False)
            require((r.returncode, r.stdout) == (1, b""), r)
            require(re.fullmatch(rb"qq trap 0x05 \(bounds\) at @[1-9][0-9]*/worker\.qq:2\n", r.stderr), r)
            labels.add(r.stderr)
        require(len(labels) == 2, labels)

    for target in (*TARGETS, "c11"):
        exe = src.parent / target
        out = exe.with_suffix(".c") if target == "c11" else exe
        data = build_release(qq, target, out, main, extra / "second.qq")
        require(all(os.fsencode(p.name) not in data for p in (root, extra)), target)
        if target == "c11":
            for cc in compilers:
                run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
                check(exe, ())
        else:
            runner = direct_runner(target, ROOT)
            if runner is not None:
                check(exe, runner)


def check_c11_row_widths(qq, src, compilers):
    src = src.with_name("a.qq")
    out, exe = src.with_suffix(".c"), src.with_name("row_width")
    # The assertion reason and filename offset together need six bits.
    for line, width in ((3, 8), (4, 16), (1023, 16), (1024, 32)):
        src.write_text("main() uses io panic:\n" + "\n" * (line - 2) + " assert(args_len()==2)\n")
        run(qq, "build", "--release", "-t", "c11", "-o", out, src)
        data = out.read_bytes()
        check_reason_counts(data, {1: 1})
        check_invalid_table(data, b" reasons[]={0,0,};", b" reasons[]={0,256,};")
        check_invalid_table(data, b"U,\n};\nconst char *text=", b",\n};\nconst char *text=")
        if f"static const uint{width}_t qq_sites[]".encode() not in data:
            raise AssertionError((line, width))
        expected = f"qq trap 0x01 (assert) at a.qq:{line}\n".encode()
        for cc in compilers:
            run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
            result = run(exe, check=False)
            expect(result, trap=expected)


def check_wide_c11_labels(qq, src, compilers):
    # The final location needs 17 bits of file offset and 3 bits of reason.
    suffix = "/".join([letter * 120 for letter in "abcd"] + ["worker"])
    paths = [f"m{i:03d}/{suffix}" for i in range(136)]
    imports = []
    body = ["main() uses io:", " i=args_len()-1"]
    read = "read(s str,i uint) uint:\n s[i] as uint\n"
    for i, path in enumerate(paths):
        imports.append(f"import {path} as m{i}")
        body.append(f' if i=={i + 1}: print_u(m{i}.read("a",i))')
        module = src.parent / (path + ".qq")
        module.parent.mkdir(parents=True)
        module.write_text(read)
    src.write_text("\n".join(imports + body) + "\n")
    out, exe = src.with_suffix(".c"), src.with_name("wide_labels")
    for line in (4095, 4096):
        module.write_text("\n" * (line - 2) + read)
        run(qq, "build", "--release", "-t", "c11", "-o", out, src)
        data = out.read_bytes()
        check_reason_counts(data, {5: len(paths)})
        require(b"static const unsigned char labels[]={" in data, "label table")
        if line == 4095:
            require(b"static const uint32_t qq_sites[]" in data, "packed table")
        else:
            require(b"uint32_t reason,file;" in data, "wide table")
            check_invalid_table(data, b" qq_sites[]={\n{5,", b" qq_sites[]={\n{5,,")
            check_invalid_table(data, b" qq_sites[]={\n{5,", b" qq_sites[]={\n{6,")
        expected = f"qq trap 0x05 (bounds) at {paths[-1]}.qq:{line}\n".encode()
        for cc in compilers:
            run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
            result = run(exe, *(["x"] * len(paths)), check=False)
            expect(result, trap=expected)

    # Keep line entries small and extend the run starts past 32 bits.
    head, rest = read.split("\n", 1)
    checks = "".join(f" if i=={i}: return s[i] as uint\n" for i in range(1, 33))
    for path in paths:
        (src.parent / (path + ".qq")).write_text(head + "\n" + checks + rest)
    run(qq, "build", "--release", "-t", "c11", "-o", out, src)
    data = out.read_bytes()
    check_reason_counts(data, {5: len(paths) * 33})
    runs = re.search(rb"static const uint64_t qq_runs\[\]=\{\n([\dUL,\n]+)\};", data)
    require(runs and max(map(int, re.findall(rb"(\d+)ULL,", runs[1]))) > 0xffffffff, "wide run offsets")
    for cc in compilers:
        run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
        for i in (1, 124, 125, len(paths)):
            line = i + 1 if i <= 32 else 34
            expected = f"qq trap 0x05 (bounds) at {paths[i-1]}.qq:{line}\n".encode()
            result = run(exe, *(["x"] * i), check=False)
            expect(result, trap=expected)


def check_c11_run_layout(qq, src, compilers):
    def reads(name, start, stop):
        return [
            f"{name}(s str,i,n uint) uint:",
            *(f" if n=={n}: return s[i] as uint" for n in range(start, stop)),
            " 0",
        ]

    src = src.with_name("sites.qq")
    src.with_name("runner.qq").write_text("\n".join(reads("read", 81, 161)) + "\n")
    src.write_text("\n".join([
        "import runner",
        *reads("first", 2, 81),
        "main() uses io panic:",
        " n=args_len()",
        " i=n-1",
        " if n<=80: print_u(first(arg(1),i,n))",
        " elif n<=160: print_u(runner.read(arg(1),i,n))",
        " else: print_u(last(arg(1),i,n))",
        "last(s str,i,n uint) uint uses panic:",
        *(f" if n=={n}: assert(i==0)" for n in range(161, 241)),
        " if n==241: return s[i] as uint",
        " 0",
    ]) + "\n")
    cases = (
        (2, "0x05 (bounds) at sites.qq:3"), (80, "0x05 (bounds) at sites.qq:81"),
        (81, "0x05 (bounds) at runner.qq:2"), (160, "0x05 (bounds) at runner.qq:81"),
        (161, "0x01 (assert) at sites.qq:90"), (240, "0x01 (assert) at sites.qq:169"),
        (241, "0x05 (bounds) at sites.qq:170"),
    )
    out, exe = src.with_suffix(".c"), src.with_name("site_runs")
    run(qq, "build", "--release", "-t", "c11", "-o", out, src)
    data = out.read_bytes()
    check_reason_counts(data, {5: 160, 1: 80})
    require(b"static const uint8_t qq_sites[]" in data and b" qq_runs[]={" in data, "compact runs")
    for cc in compilers:
        run(cc, "-std=c11", "-O3", "-pedantic-errors", out, "-o", exe)
        ok = run(exe, "xx")
        expect(ok, b"120\n")
        for n, location in cases:
            bad = run(exe, *(["x"] * (n-1)), check=False)
            expected = f"qq trap {location}\n".encode()
            expect(bad, trap=expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    compilers = [cc for cc in ("gcc", "clang") if shutil.which(cc)] or ["cc"]
    source = "selfhost/src/query_cache_trap_test.qq"
    watch = run(args.qq.resolve(), "test", "--json", "--release", "--no-cache", "-t", "native",
                source, cwd=ROOT, timeout=75)
    expected = {(source, "watch reshape preserves relative trap paths"): 1}
    check_test_report(watch.stdout, expected, "native", verify=False, release=True, label=source)
    with tempfile.TemporaryDirectory(prefix="qq_release_traps_") as work:
        src = Path(work) / "main.qq"
        src.write_text(SOURCE)
        src.with_name("helper.qq").write_text(HELPER)
        for target in (*TARGETS, "c11"):
            check_target(args.qq.resolve(), src, target, compilers)
        check_optimized_sites(args.qq.resolve(), src)
        check_foreign_name(args.qq.resolve(), src, compilers)
        check_no_traps(args.qq.resolve(), src)
        check_c11_calls(args.qq.resolve(), src)
        check_qualified_locations(args.qq.resolve(), src, compilers)
        check_multi_root_locations(args.qq.resolve(), src, compilers)
        check_c11_row_widths(args.qq.resolve(), src, compilers)
        check_c11_run_layout(args.qq.resolve(), src, compilers)
        check_wide_c11_labels(args.qq.resolve(), src, compilers)


if __name__ == "__main__":
    main()
