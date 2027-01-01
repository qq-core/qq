#!/usr/bin/env python3
"""Compare qq, Clang, Rust and Go on concurrent and single-threaded workloads."""
import argparse
import os
import shutil
import statistics
import tempfile
import time

if __package__:
    from .suite import check_kernel
    from .suite_v3_kernels import EXTRA, PARALLEL
    from .measure import ROOT, RUST_OPT, bench_kernel, fmt_rss, host, peak_rss, require_tools, run
else:
    from suite import check_kernel
    from suite_v3_kernels import EXTRA, PARALLEL
    from measure import ROOT, RUST_OPT, bench_kernel, fmt_rss, host, peak_rss, require_tools, run

QQ = os.environ.get("QQ_BIN", os.path.join(ROOT, "bin", "qq"))


def worker_count():
    # Use one width for every runtime, even when the CPU mask covers only part of the host.
    available = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return min(4096, available or 1)


def main():
    ap = argparse.ArgumentParser(description="Extended qq benchmark vs Go, Rust, and Clang.")
    ap.add_argument("--only", default="", help="Comma-separated subset of section-3 benchmarks (e.g. par_mix_dyn,div_mix)")
    args = ap.parse_args()
    all_names = (*PARALLEL, "div_mix", "iface_disp")
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    if any(name not in all_names for name in only):
        ap.error(f"--only expects names from {', '.join(all_names)}")
    compiler = os.path.abspath(shutil.which(QQ) or QQ)
    require_tools(compiler, "clang", "rustc", "go")
    version = run([compiler, "--version"]).stdout.strip()
    gover = run(["go", "version"]).stdout.strip()
    print(f"# qq Extended Benchmark (vs Go, Rust, Clang)\n- Host: {host()}")
    print(f"- `{version}` with `qq build --release` | `{gover}`\n")
    with tempfile.TemporaryDirectory(prefix="qq_v3b_") as tmp:
        # Go compile time & hello size & 5k LOC compile time
        gmod = os.path.join(tmp, "gomod")
        os.makedirs(gmod)
        open(f"{gmod}/go.mod", "w").write("module bench\ngo 1.22\n")
        if not only:
            open(f"{gmod}/hello.go", "w").write('package main\nimport "fmt"\nfunc main(){fmt.Println("hello")}\n')
            g5 = ['package main\nimport "fmt"\n']
            for k in range(625):
                g5.append(
                    f"func fn_{k}(x uint64) uint64 {{\n a:=x+{k}; b:=a*3+1; c:=b^(a>>2)\n"
                    f" if c>100 {{ c-=50 }}\n for i:=uint64(0);i<4;i++ {{ c+=i+{k} }}\n return c\n}}\n"
                )
            g5.append("func main(){\n var s uint64\n" + "".join(f" s+=fn_{k}({k})\n" for k in range(625)) + " fmt.Println(s)\n}\n")
            open(f"{gmod}/s5.go", "w").write("".join(g5))

            run(["go", "build", "-o", f"{gmod}/hello_go", "hello.go"], cwd=gmod)
            h_sz = os.path.getsize(f"{gmod}/hello_go")
            run(["go", "build", "-ldflags=-s -w", "-o", f"{gmod}/hello_go_s", "hello.go"], cwd=gmod)
            hs_sz = os.path.getsize(f"{gmod}/hello_go_s")

            # Keep a warm Go cache but use a distinct source and output for each run.
            def bench_go(src, runs=5):
                base_txt = open(f"{gmod}/{src}").read()
                ts = []
                for i in range(runs + 1):
                    cur = f"{gmod}/run_{i}_{src}"
                    open(cur, "w").write(f"// iter {i}\n" + base_txt)
                    out = f"{gmod}/out_{i}_{src}"
                    t0 = time.perf_counter()
                    run(["go", "build", "-o", out, cur], cwd=gmod)
                    dt = (time.perf_counter() - t0) * 1e3
                    if i > 0: ts.append(dt)
                return statistics.median(ts), min(ts)

            gm12, gmn12 = bench_go("hello.go")
            gm5, gmn5 = bench_go("s5.go")
            grss = peak_rss(["go", "build", "-o", f"{gmod}/rss_go", "s5.go"], cwd=gmod)
            print("## 1. Go Compile & Footprint\n")
            print(f"- `go build` hello: **{gm12:.2f} ms** (min {gmn12:.2f} ms) | 5k LOC (625 fns): **{gm5:.2f} ms** (min {gmn5:.2f} ms)")
            print(f"- `go build` 5k LOC peak RSS: **{fmt_rss(grss)}**")
            print(f"- `hello` binary: **{h_sz:,} B** (`-ldflags=-s -w`: **{hs_sz:,} B**)\n")

            print("## 2. Go Single-Threaded Runtime Baselines (median / min ms)\n")
            for k in ("go_mix_work", "go_fib_rec", "go_quicksort", "go_matmul"):
                p = f"{gmod}/{k}.go"; b = f"{gmod}/{k}"
                open(p, "w").write(EXTRA[k]["go"])
                run(["go", "build", "-o", b, p], cwd=gmod)
                times, chk = bench_kernel(k[3:], {"go": b})
                print(f"- `{k[3:]}`: **{times['go']} ms** (`{chk}`)")
            print()

        selected = only if only else all_names
        rounds = 12
        print(f"## 3. Extended Benchmarks (2 warmups + {rounds} balanced rounds, median / min ms)\n")
        workers = worker_count() if any(name in PARALLEL for name in selected) else None
        if workers:
            print(f"- Requested workers per parallel program: {workers}")
        for name in selected:
            print(f"- `{name}`: {EXTRA[name]['desc']}")
        print()
        print(f"| Benchmark | `qq` | `clang -O3` | `{' '.join(RUST_OPT)}` | `go build` | Checksum |")
        print("|---|---:|---:|---:|---:|---:|")
        for name in selected:
            spec = EXTRA[name]
            pq, pr, pc, pg = (f"{tmp}/{name}.{e}" for e in ("qq", "rs", "c", "go"))
            open(pq, "w").write(spec["qq"]); open(pr, "w").write(spec["rs"])
            open(pc, "w").write(spec["c"]); open(pg, "w").write(spec["go"])
            bq, br, bc, bg = (f"{tmp}/{name}_{s}" for s in ("q", "r", "c", "g"))
            check_kernel(compiler, pq)
            run([compiler, "build", "--release", "-o", bq, pq])
            run(["clang", "-O3", "-pthread", pc, "-o", bc])
            run([*RUST_OPT, pr, "-o", br])
            run(["go", "build", "-o", bg, pg], cwd=gmod)
            binaries = {"qq": bq, "c": bc, "r": br, "g": bg}
            res, chk = bench_kernel(name, binaries, runs=rounds, args=(str(workers),) if name in PARALLEL else ())
            print(f"| `{name}` | {res['qq']} | {res['c']} | {res['r']} | {res['g']} | `{chk}` |")
        print()


if __name__ == "__main__":
    main()
