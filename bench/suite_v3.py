#!/usr/bin/env python3
"""Compare qq, Clang, Rust and Go on concurrent and single-threaded workloads."""
import argparse
import os
from pathlib import Path
import shutil
import statistics
import tempfile
import time

if __package__:
    from .suite import PROGS, check_kernel, check_product, write_sources
    from .suite_go_kernels import GO_KERNELS
    from .suite_v3_kernels import EXTRA, PARALLEL
    from .measure import (ROOT, RUST_OPT, bench_kernel, fmt_rss, go_build_env, go_runtime_env,
                          host, peak_rss, require_tools, run)
else:
    from suite import PROGS, check_kernel, check_product, write_sources
    from suite_go_kernels import GO_KERNELS
    from suite_v3_kernels import EXTRA, PARALLEL
    from measure import (ROOT, RUST_OPT, bench_kernel, fmt_rss, go_build_env, go_runtime_env,
                         host, peak_rss, require_tools, run)

QQ = os.environ.get("QQ_BIN", os.path.join(ROOT, "bin", "qq"))


def worker_count():
    # Use one width for every runtime, even when the CPU mask covers only part of the host.
    available = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return min(4096, available or 1)


def go_builds(gmod, runs):
    go_env = go_build_env()
    hello, stripped = gmod / "hello_go", gmod / "hello_go_s"
    run(["go", "build", "-o", hello, "hello.go"], cwd=gmod, env=go_env)
    run(["go", "build", "-ldflags=-s -w", "-o", stripped, "hello.go"], cwd=gmod, env=go_env)
    products = [(hello, "hello"), (stripped, "hello")]

    # Keep a warm Go cache but use a distinct source and output for each run.
    def sample(src, expected):
        source = (gmod / src).read_text()
        times = []
        for i in range(runs + 1):
            cur = gmod / f"run_{i}_{src}"
            text = f"// iter {i}\n" + source
            cur.write_text(text)
            out = gmod / f"out_{i}_{src}"
            start = time.perf_counter()
            run(["go", "build", "-o", out, cur], cwd=gmod, env=go_env)
            elapsed = (time.perf_counter() - start) * 1e3
            if i:
                times.append(elapsed)
            products.append((out, expected))
        return statistics.median(times), min(times), len(text.splitlines())

    checksum = "1930759"
    small = sample("hello.go", "hello")
    large = sample("s5.go", checksum)
    rss_exe = gmod / "rss_go"
    rss = peak_rss(["go", "build", "-o", rss_exe, "s5.go"], cwd=gmod, env=go_env)
    if rss is not None or rss_exe.exists():
        products.append((rss_exe, checksum))

    # Check every product, including warmups, after the last compile measurement.
    child = go_runtime_env()
    for exe, expected in products:
        check_product(f"go build {exe.name}", exe, expected, env=child)
    return small, large, rss, hello.stat().st_size, stripped.stat().st_size


def main():
    ap = argparse.ArgumentParser(description="Extended qq benchmark vs Go, Rust, and Clang.")
    cases = {name: {**spec, **GO_KERNELS[name]} for name, spec in PROGS.items()}
    cases.update(EXTRA)
    names = ", ".join(cases)
    ap.add_argument("--only", default="", help=f"Choose benchmarks by name, separated by commas ({names})")
    args = ap.parse_args()
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    if any(name not in cases for name in only):
        ap.error(f"--only expects names from {names}")
    compiler = os.path.abspath(shutil.which(QQ) or QQ)
    require_tools(compiler, "clang", "rustc", "go")
    version = run([compiler, "--version"]).stdout.strip()
    clang_v = run(["clang", "--version"]).stdout.splitlines()[0]
    rustc_v = run(["rustc", "--version"]).stdout.strip()
    with tempfile.TemporaryDirectory(prefix="qq_v3b_") as tmp:
        gmod = Path(tmp) / "gomod"
        gmod.mkdir()
        (gmod / "go.mod").write_text("module bench\ngo 1.22\n")
        go_env = go_build_env()
        child = go_runtime_env()
        gover = run(["go", "version"], cwd=gmod, env=go_env).stdout.strip()
        print(f"# qq Extended Benchmark (vs Go, Rust, Clang)\n- Host: {host()}")
        print(f"- Compilers: `{version}` | `{clang_v}` | `{rustc_v}` | `{gover}`")
        print("- The qq row uses `qq build --release`.\n")
        if not only:
            (gmod / "hello.go").write_text('package main\nimport "fmt"\nfunc main(){fmt.Println("hello")}\n')
            functions = 625
            title = f"{functions} generated functions"
            g5 = ['package main\nimport "fmt"\n']
            for k in range(functions):
                g5.append(
                    f"func fn_{k}(x uint64) uint64 {{\n a:=x+{k}; b:=a*3+1; c:=b^(a>>2)\n"
                    f" if c>100 {{ c-=50 }}\n for i:=uint64(0);i<4;i++ {{ c+=i+{k} }}\n return c\n}}\n"
                )
            calls = "".join(f" s+=fn_{k}({k})\n" for k in range(functions))
            g5.append("func main(){\n var s uint64\n" + calls + " fmt.Println(s)\n}\n")
            source = "".join(g5)
            (gmod / "s5.go").write_text(source)
            compile_runs = 5
            small, large, grss, h_sz, hs_sz = go_builds(gmod, compile_runs)
            print("## Go Compile & Footprint\n")
            print(f"We time each program separately after one warmup and report the median and minimum of "
                  f"{compile_runs} builds. Each sample uses a distinct filename and comment. "
                  "Go can reuse cached dependencies.\n")
            for label, (median, minimum, lines) in (("hello", small), (title, large)):
                print(f"- `go build` {label} ({lines} lines): **{median:.2f} ms** (min {minimum:.2f} ms)")
            print(f"- `go build` {title} ({len(source.splitlines())} lines) peak RSS: **{fmt_rss(grss)}**")
            print(f"- `hello` binary: **{h_sz:,} B** (`-ldflags=-s -w`: **{hs_sz:,} B**)\n")

        selected = only or cases
        rounds = 12
        print(f"## Runtime (2 warmups + {rounds} balanced rounds, median / min ms)\n")
        print("Timings include startup, input generation, computation, checksums and exit.\n")
        workers = worker_count() if any(name in PARALLEL for name in selected) else None
        if workers:
            print(f"- Requested workers per parallel program: {workers}. Clang adds `-pthread` for these programs.")
        for name in selected:
            print(f"- `{name}`: {cases[name]['desc']}")
        print()
        print(f"| Benchmark | `qq` | `clang -O3` | `{' '.join(RUST_OPT)}` | `go build` | Checksum |")
        print("|---|---:|---:|---:|---:|---:|")
        languages = ("qq", "c", "rs", "go")
        for name in selected:
            sources = write_sources(tmp, name, {ext: cases[name][ext] for ext in languages})
            binaries = {ext: f"{tmp}/{name}_{ext}" for ext in languages}
            parallel = name in PARALLEL
            threads = ["-pthread"] if parallel else []
            arguments = (str(workers),) if parallel else ()
            check_kernel(compiler, sources["qq"][0])
            run([compiler, "build", "--release", "-o", binaries["qq"], sources["qq"][0]])
            run(["clang", "-O3", *threads, sources["c"][0], "-o", binaries["c"]])
            run([*RUST_OPT, sources["rs"][0], "-o", binaries["rs"]])
            run(["go", "build", "-o", binaries["go"], sources["go"][0]], cwd=gmod, env=go_env)
            res, chk = bench_kernel(name, binaries, runs=rounds, args=arguments, env=child)
            print(f"| `{name}` | {res['qq']} | {res['c']} | {res['rs']} | {res['go']} | `{chk}` |")
        print()


if __name__ == "__main__":
    main()
