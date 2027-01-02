#!/usr/bin/env python3
"""Swift compile time, binary size and runtime with the same workloads as suite.py."""
from pathlib import Path
import tempfile

if __package__:
    from .measure import bench_kernel, fmt_rss, host, peak_rss, require_tools, run
    from .suite import bench_builds, check_product, product_size
else:
    from measure import bench_kernel, fmt_rss, host, peak_rss, require_tools, run
    from suite import bench_builds, check_product, product_size

MIX = """\
let n: UInt64 = 100_000_000 &+ (UInt64(CommandLine.arguments.count) >> 20)
var acc: UInt64 = 0xcbf29ce484222325
var i: UInt64 = 0
while i < n {
    acc ^= i &* 0x9e3779b97f4a7c15
    acc = acc &* 0x100000001b3
    acc ^= acc >> 33
    i &+= 1
}
print(acc)
"""
FIB = """\
func fib(_ n: UInt64) -> UInt64 { n < 2 ? n : fib(n &- 1) &+ fib(n &- 2) }
let n: UInt64 = 38 &+ (UInt64(CommandLine.arguments.count) >> 20)
print(fib(n))
"""
QSORT = """\
let n = 2_000_000 + (CommandLine.arguments.count >> 20)
var a = [UInt64](repeating: 0, count: n)
var x: UInt64 = 0x123456789abcdef
for i in 0..<n {
    x = x &* 6364136223846793005 &+ 1442695040888963407
    a[i] = x
}
a.sort()
var sum = a[0]
for i in 1..<n {
    if a[i] <= a[i - 1] { fatalError("out of order") }
    sum &+= a[i] &* UInt64(i + 1)
}
print(sum)
"""
MATMUL = """\
let n = 256 + (CommandLine.arguments.count >> 20)
var a = [Double](repeating: 0, count: n * n)
var b = [Double](repeating: 0, count: n * n)
var c = [Double](repeating: 0, count: n * n)
for i in 0..<n {
    for j in 0..<n {
        a[i * n + j] = Double((i * 17 + j * 31) & 255) * 0.00390625
        b[i * n + j] = Double((i * 13 + j * 7 + 5) & 255) * 0.00390625
    }
}
for i in 0..<n {
    let ai = i * n; let ci = i * n
    for k in 0..<n {
        let aik = a[ai + k]; let bk = k * n
        for j in 0..<n { c[ci + j] += aik * b[bk + j] }
    }
}
var sum = 0.0
for (i, x) in c.enumerated() { sum += x * Double(i % 251 + 1) }
print(UInt64(sum * 65536.0))
"""


def generated_source(count):
    functions = []
    for k in range(count):
        functions.append(
            f"func fn_{k}(_ x: UInt64) -> UInt64 {{\n"
            f" let a = x &+ {k}\n let b = a &* 3 &+ 1\n var c = b ^ (a >> 2)\n"
            f" if c > 100 {{ c &-= 50 }}\n for i: UInt64 in 0..<4 {{ c &+= i &+ {k} }}\n return c\n}}\n"
        )
    functions.append("var s: UInt64 = 0\n")
    functions.extend(f"s &+= fn_{k}({k})\n" for k in range(count))
    functions.append("print(s)\n")
    return "".join(functions)


def time_build(tmp, name, source, expected):
    path = tmp / f"{name}.swift"
    path.write_text(source, encoding="utf-8")
    cmd = ["swiftc", "-O", path, "-o", tmp / name]
    label = f"swiftc -O {name}"
    times = bench_builds({label: cmd}, expected, runs=10, warmup=1)
    median, minimum, _ = times[label]
    return cmd, median, minimum


def main():
    require_tools("swiftc")
    ver = run(["swiftc", "--version"]).stdout.splitlines()[0]
    print(f"# Swift Baseline ({ver})\n- Host: {host()}\n")
    with tempfile.TemporaryDirectory(prefix="qq_swift_") as directory:
        tmp = Path(directory)
        hello, hm, hmn = time_build(tmp, "hello", 'print("hello")\n', "hello")
        count = 625
        source = generated_source(count)
        checksum = "1930759"
        large, m5, mn5 = time_build(tmp, "s5", source, checksum)

        # The timed products were checked and removed. Check the size and memory builds separately.
        run(hello)
        check_product("swiftc -O hello", hello[-1], "hello")
        hsz = product_size(hello[-1])
        rss = peak_rss(large)
        if rss is not None or large[-1].exists():
            check_product("swiftc -O s5", large[-1], checksum)

        print("One warmup and ten builds of each unchanged source. Each executable is checked after timing.\n")
        print(f"- `swiftc -O` hello: **{hm:.2f} ms** (min {hmn:.2f} ms) | `hello` binary: **{hsz:,} B**")
        print(f"- `swiftc -O` {count} functions ({len(source.splitlines())} lines): **{m5:.2f} ms** "
              f"(min {mn5:.2f} ms) | peak RSS: **{fmt_rss(rss)}** | checksum `{checksum}`\n")
        print("Two warmups and twelve alternating rounds. Times show the median and minimum in ms.\n")
        print("| Benchmark | `swiftc -O` | `swiftc -Ounchecked` | Checksum |")
        print("|---|---:|---:|---:|")
        for name, src in (("mix_work", MIX), ("fib_rec", FIB), ("quicksort", QSORT), ("matmul", MATMUL)):
            path = tmp / f"{name}.swift"
            path.write_text(src, encoding="utf-8")
            binaries = {flag: tmp / f"{name}_{flag}" for flag in ("O", "Ounchecked")}
            for flag, binary in binaries.items():
                run(["swiftc", f"-{flag}", path, "-o", binary])
            times, chk = bench_kernel(name, binaries, runs=12)
            print(f"| `{name}` | {times['O']} | {times['Ounchecked']} | `{chk}` |")


if __name__ == "__main__":
    main()
