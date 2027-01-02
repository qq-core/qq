#!/usr/bin/env python3
"""Compare qq, Clang and Rust compilation, runtime, binary size and token count."""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from .suite_kernels import C_HEADERS, HEAP_KERNELS
    from .verify_receipts import unique_fields
    from .measure import (BENCH_QQ, CHECKSUMS, ROOT, RUN_A64, RUST_OPT, bench_group, bench_kernel,
                          host, peak_rss, require_tools, run)
else:
    from suite_kernels import C_HEADERS, HEAP_KERNELS
    from verify_receipts import unique_fields
    from measure import (BENCH_QQ, CHECKSUMS, ROOT, RUN_A64, RUST_OPT, bench_group, bench_kernel,
                         host, peak_rss, require_tools, run)

QQ = os.environ.get("QQ_BIN", os.path.join(ROOT, "bin", "qq"))

HELLO = {
    "qq": 'main() uses io:\n puts("hello")\n',
    "c": '#include <stdio.h>\nint main(void) {\n    puts("hello");\n    return 0;\n}\n',
    "rs": 'fn main() {\n    println!("hello");\n}\n',
}

MIX_C = C_HEADERS + """\
static uint64_t mix_work(uint64_t iters) {
    uint64_t acc = 0xcbf29ce484222325ULL;
    for (uint64_t i = 0; i < iters; i++) {
        acc ^= i * 0x9e3779b97f4a7c15ULL;
        acc *= 0x100000001b3ULL;
        acc ^= acc >> 33;
    }
    return acc;
}
"""

MIX_RS = """\
fn mix_work(iters: u64) -> u64 {
    let mut acc: u64 = 0xcbf29ce484222325;
    for i in 0..iters {
        acc ^= i.wrapping_mul(0x9e3779b97f4a7c15);
        acc = acc.wrapping_mul(0x100000001b3);
        acc ^= acc >> 33;
    }
    acc
}
"""

BENCH_SMALL_C = MIX_C + """\
int main(void) { printf("%" PRIu64 "\\n", mix_work(2000000)); return 0; }
"""

BENCH_SMALL_RS = MIX_RS + """\
fn main() {
    println!("{}", mix_work(2_000_000));
}
"""


PROGS = {
    "mix_work": {
        "qq": """\
mix_work(iters):
 acc=0xcbf29ce484222325
 for i..iters:
  acc^=i*0x9e3779b97f4a7c15
  acc*=0x100000001b3
  acc^=acc>>33
 acc

main() uses io:
 n=100_000_000+(args_len()>>20)
 print_u(mix_work(n))
""",
        "c": MIX_C + """\
int main(int argc, char **argv) {
    uint64_t n = 100000000ULL + (argc >> 20);
    printf("%" PRIu64 "\\n", mix_work(n));
    return 0;
}
""",
        "rs": MIX_RS + """\
fn main() {
    let n = 100_000_000 + (std::env::args().len() as u64 >> 20);
    println!("{}", mix_work(n));
}
""",
    },
    "fib_rec": {
        "qq": """\
fib(n):
 if n<2: return n
 fib(n-1)+fib(n-2)

main() uses io:
 n=38+(args_len()>>20)
 print_u(fib(n))
""",
        "c": C_HEADERS + """\
static uint64_t fib(uint64_t n) {
    if (n < 2) return n;
    return fib(n - 1) + fib(n - 2);
}
int main(int argc, char **argv) {
    uint64_t n = 38 + (argc >> 20);
    printf("%" PRIu64 "\\n", fib(n));
    return 0;
}
""",
        "rs": """\
fn fib(n: u64) -> u64 {
    if n < 2 { return n; }
    fib(n - 1) + fib(n - 2)
}
fn main() {
    let n = 38 + (std::env::args().len() as u64 >> 20);
    println!("{}", fib(n));
}
""",
    },
    **HEAP_KERNELS,
}


def gen_synthetic(tmp, n_fns, tag):
    qq, c, rs = [], [C_HEADERS], []
    for k in range(n_fns):
        qq.append(f"fn_{k}(x):\n a=x+{k}\n b=a*3+1\n c=b^(a>>2)\n if c>100: c-=50\n for i..4: c+=i+{k}\n c\n")
        c.append(
            f"static uint64_t fn_{k}(uint64_t x){{\n uint64_t a=x+{k};\n uint64_t b=a*3+1;\n"
            f" uint64_t c=b^(a>>2);\n if(c>100) c-=50;\n for(uint64_t i=0;i<4;i++) c+=i+{k};\n return c;\n}}\n"
        )
        rs.append(
            f"fn fn_{k}(x:u64)->u64{{\n let a=x.wrapping_add({k});\n let b=a.wrapping_mul(3).wrapping_add(1);\n"
            " let mut c=b^(a>>2);\n if c>100{c=c.wrapping_sub(50);}\n"
            f" for i in 0..4{{c=c.wrapping_add(i+{k});}}\n c\n}}\n"
        )
    qq.append("main() uses io:\n s=0\n" + "".join(f" s+=fn_{k}({k})\n" for k in range(n_fns)) + " print_u(s)\n")
    c.append("int main(void){\n uint64_t s=0;\n" + "".join(f" s+=fn_{k}({k});\n" for k in range(n_fns))
             + ' printf("%" PRIu64 "\\n",s);\n return 0;\n}\n')
    rs.append("fn main(){\n let mut s:u64=0;\n" + "".join(f" s=s.wrapping_add(fn_{k}({k}));\n" for k in range(n_fns))
              + ' println!("{}",s);\n}\n')
    return write_sources(tmp, tag, {"qq": "".join(qq), "c": "".join(c), "rs": "".join(rs)})


def write_sources(tmp, tag, sources):
    paths = {}
    for ext, text in sources.items():
        path = Path(tmp) / f"{tag}.{ext}"
        path.write_text(text, encoding="utf-8")
        paths[ext] = (str(path), len(text.splitlines()))
    return paths


def bench_wasm_v8(wasm_path, runs=7, warmup=2):
    # Both kernels take no inputs and must print one unsigned checksum per call.
    js = """
const [path, runs, warmup] = process.argv.slice(1)
const program = new WebAssembly.Module(require("fs").readFileSync(path))
const times = []
let out
for (let k = -Number(warmup); k < Number(runs); k++) {
    let value
    const {exports} = new WebAssembly.Instance(program, {env: {
        args_len() { return 0 },
        trap(code) { throw new Error("Wasm trap " + code) },
        print_u64(v) {
            if (value !== null) throw new Error("Unexpected Wasm output")
            value = BigInt.asUintN(64, v).toString()
        }
    }})
    if (exports.__qq_init) exports.__qq_init()
    value = null
    const start = performance.now()
    const status = exports.main()
    const elapsed = performance.now() - start
    if (status !== undefined && status !== 0 && status !== 0n) throw new Error("Wasm exit " + status)
    if (value === null || (out !== undefined && value !== out)) throw new Error("Missing or inconsistent Wasm checksum")
    out = value
    if (k >= 0) times.push(elapsed)
}
console.log(JSON.stringify({times, out}))
"""
    data = json.loads(run(["node", "-e", js, wasm_path, str(runs), str(warmup)]).stdout)
    return statistics.median(data["times"]), min(data["times"]), data["out"]


def count_tokens(compiler, programs):
    module = os.environ.get("QQ_TIKTOKEN_PATH", os.path.join(ROOT, "node_modules", "js-tiktoken"))
    if not shutil.which("node") or not os.path.isdir(module):
        return None
    if __package__:
        from .agent_cost.compare_langs import tokenize_batch
    else:
        from agent_cost.compare_langs import tokenize_batch

    texts = {}
    for name, sources in programs.items():
        for ext in ("qq", "rs", "c"):
            texts[f"{name}.{ext}"] = Path(sources[ext][0]).read_bytes().decode("utf-8")
        pretty = run([compiler, "fmt", "--pretty", sources["qq"][0]]).stdout
        if not pretty.strip():
            raise ValueError(f"Empty formatted source for {name}")
        texts[f"{name}.pretty"] = pretty
    counts = tokenize_batch(texts)
    if counts is None:
        return None
    return {name: [counts[f"{name}.{ext}"]["o200k"] for ext in ("qq", "rs", "c", "pretty")] for name in programs}


def product_size(exe):
    size = os.path.getsize(exe)
    if not size or not Path(exe).is_file():
        raise RuntimeError(f"Expected a nonempty build output at {exe}")
    return size


def check_product(label, exe, expected, *, env=None):
    out = subprocess.run([exe], cwd=ROOT, env=env, capture_output=True, check=True, timeout=60).stdout
    if out != (expected + "\n").encode():
        raise RuntimeError(f"{label} printed {out!r}, expected {expected}")


def bench_builds(commands, expected, runs, warmup):
    # Keep the compiler arguments fixed and run the products only after the whole group finishes.
    products = []

    def collect(label, cmd):
        if cmd[1] == "check":
            return
        path = Path(cmd[-1])
        saved = path.rename(path.with_name(f"{path.name}.{len(products)}"))
        products.append((label, saved))

    results = bench_group(commands, runs, warmup, after_run=collect)
    for label, exe in products:
        if expected is None:
            product_size(exe)
        else:
            check_product(label, exe, expected)
        exe.unlink()
    return results


def check_kernel(compiler, source):
    raw = run([compiler, "safety", "--json", source]).stdout
    report = json.loads(raw, object_pairs_hook=unique_fields)
    if not isinstance(report, dict) or report.get("ok") is not True:
        raise ValueError(f"Failed safety check for {source}")
    for key in ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks"):
        if type(report.get(key)) is not int or report[key] != 0:
            raise ValueError(f"{source} must have zero {key}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=QQ, help="Compiler path (defaults to QQ_BIN or bin/qq)")
    parser.add_argument("--targets", action="store_true", help="Include extra targets and Wasm timings in Node")
    parser.add_argument("--keep-dir", help="Save selected binaries and generated C here")
    args = parser.parse_args()
    compiler = os.path.abspath(shutil.which(args.qq) or args.qq)
    require_tools(compiler, "clang", "rustc")
    keep_dir = args.keep_dir
    if keep_dir:
        os.makedirs(keep_dir, exist_ok=True)

    version = run([compiler, "--version"]).stdout.strip()
    clang_v = run(["clang", "--version"]).stdout.splitlines()[0]
    rustc_v = run(["rustc", "--version"]).stdout.strip()
    print(f"# qq Benchmark Suite\n- Host: {host()}")
    print(f"- Compilers: `{version}` | `{clang_v}` | `{rustc_v}`")
    print("- The qq row uses `qq build --release`.\n")
    rust = " ".join(RUST_OPT)
    other = "native" if RUN_A64 else "aarch64"

    def build(src, out, target=None):
        flags = ["-t", target] if target else []
        return [compiler, "build", "--release", *flags, src, "-o", out]

    with tempfile.TemporaryDirectory(prefix="qq_suite_") as tmp:
        small = write_sources(tmp, "bench", {"c": BENCH_SMALL_C, "rs": BENCH_SMALL_RS})
        small["qq"] = (BENCH_QQ, len(Path(BENCH_QQ).read_bytes().splitlines()))
        medium, large = 125, 625
        s1 = gen_synthetic(tmp, medium, "syn1k")
        s5 = gen_synthetic(tmp, large, "syn5k")

        large_checksum = "1930759"
        workloads = [
            ("mix", small, "sb", "4058996834886834854"),
            (f"{medium} generated functions", s1, "s1", "73039"),
            (f"{large} generated functions", s5, "s5", large_checksum),
        ]
        cache = ("qq can reuse cached checks and code." if os.environ.get("QQ_NO_CACHE", "") in ("", "0")
                 else "QQ_NO_CACHE disables the qq compiler cache.")
        print("## 1. Compile Time (ms)\n\nOne warmup and ten interleaved rounds on unchanged sources. "
              f"{cache} We run and check every executable after timing its group.\n")
        for title, sources, tag, expected in workloads:
            pq, pc, pr = (sources[ext][0] for ext in ("qq", "c", "rs"))
            cmds = {
                "qq": build(pq, f"{tmp}/{tag}_qq"),
                "clang -O0": ["clang", "-O0", pc, "-o", f"{tmp}/{tag}_c0"],
                "clang -O3": ["clang", "-O3", pc, "-o", f"{tmp}/{tag}_c3"],
                "rustc -C opt-level=0": ["rustc", "-C", "opt-level=0", pr, "-o", f"{tmp}/{tag}_r0"],
                rust: [*RUST_OPT, pr, "-o", f"{tmp}/{tag}_r3"],
            }
            results = bench_builds(cmds, expected, runs=10, warmup=1)
            print(f"### {title} ({sources['qq'][1]} qq lines, {sources['c'][1]} C, {sources['rs'][1]} Rust) "
                  f"(checksum {expected})\n")
            print("| Compiler | Median (ms) | Min (ms) |\n|---|---:|---:|")
            for label, (med, mn, _) in results.items():
                print(f"| `{label}` | {med:.2f} | {mn:.2f} |")
            print()

        print(f"## 2. Peak RSS During Compilation ({large} generated functions)\n")
        print("| Compiler | Peak RSS (bytes) | Peak RSS (MiB) |")
        print("|---|---:|---:|")
        rss_cmds = [
            ("qq", build(s5["qq"][0], f"{tmp}/rss_qq")),
            ("clang -O3", ["clang", "-O3", s5["c"][0], "-o", f"{tmp}/rss_c3"]),
            (rust, [*RUST_OPT, s5["rs"][0], "-o", f"{tmp}/rss_r3"]),
        ]
        for label, cmd in rss_cmds:
            size = peak_rss(cmd)
            if size is not None or Path(cmd[-1]).is_file():
                check_product(label, cmd[-1], large_checksum)
            values = f"{size:,} | {size / (1024 * 1024):.2f}" if size is not None else "— | —"
            print(f"| `{label}` | {values} |")
        print()

        # 3. Runtime benchmarks
        rounds = 12
        print(f"## 3. Runtime (2 warmups + {rounds} balanced rounds, median / min ms)\n")
        print(f"| Benchmark | `qq` | `clang -O3` | `{rust}` | Checksum (all matched) |")
        print("|---|---:|---:|---:|---:|")
        wasm_rows = []
        programs = {}
        for name, srcs in PROGS.items():
            sources = write_sources(tmp, name, srcs)
            programs[name] = sources
            pq, pc, pr = (sources[ext][0] for ext in ("qq", "c", "rs"))
            b_qq, b_c, b_r = (os.path.join(tmp, f"{name}_{s}") for s in ("qq", "c", "r"))
            check_kernel(compiler, pq)
            run(build(pq, b_qq))
            run(["clang", "-O3", pc, "-o", b_c])
            run([*RUST_OPT, pr, "-o", b_r])
            if keep_dir and name in ("mix_work", "fib_rec", "sieve"):
                base = os.path.join(keep_dir, name)
                shutil.copy(b_c, base + "_c")
                shutil.copy(b_qq, base + ("_a64" if RUN_A64 else "_nat"))
                extra = base + ("_nat" if RUN_A64 else "_a64")
                run(build(pq, extra, other))
                run(build(pq, base + ".c", "c11"))

            res, chk = bench_kernel(name, {"qq": b_qq, "c": b_c, "r": b_r}, runs=rounds)
            print(f"| `{name}` | {res['qq']} | {res['c']} | {res['r']} | `{chk}` |")

            if args.targets and name in ("mix_work", "sieve") and shutil.which("node"):
                bw = os.path.join(tmp, f"{name}.wasm")
                run(build(pq, bw, "wasm32"))
                wm, wmn, wo = bench_wasm_v8(bw, runs=7, warmup=2)
                if wo != chk:
                    raise AssertionError(f"wasm32 checksum mismatch on {name}: {wo} != {chk}")
                wasm_rows.append((name, wm, wmn, wo))
        print(
            "\n_Notes: Timings include startup, input generation, computation, checksums and exit. "
            "The qq roots have no unsafe blocks, mem effects or externs. "
            "All three sieves keep one byte per integer and skip already marked even multiples after 2. "
            "Both `sieve` and `byte_scan` count in blocks of up to 128 bytes in all three languages. "
            "`quicksort` compares Hoare quicksort in qq and C against Rust's `sort_unstable`. "
            "`hashmap` compares `U64Map`, a linear-probing C table and Rust's `HashMap`. "
            "Hashmap compares different table implementations as well as compiler output._\n"
        )
        if wasm_rows:
            print("### `qq build --release -t wasm32` in Node (excluding startup)\n")
            print("| Benchmark | Median (ms) | Min (ms) | Checksum |")
            print("|---|---:|---:|---:|")
            for name, wm, wmn, wo in wasm_rows:
                print(f"| `{name}` | {wm:.2f} | {wmn:.2f} | `{wo}` |")
            print()

        # 4. Binary sizes
        print("## 4. Binary Sizes (bytes)\n")
        rust_lto = [*RUST_OPT, "-C", "strip=symbols", "-C", "lto"]
        labels = ["qq", "clang -O3", rust, " ".join(rust_lto)]
        print("| Program | " + " | ".join(f"`{label}`" for label in labels) + " |")
        print("|---|" + "---:|" * len(labels))
        for name, srcs in (("hello", HELLO), ("mix_work", PROGS["mix_work"])):
            sources = write_sources(tmp, f"sz_{name}", srcs)
            pq, pc, pr = (sources[ext][0] for ext in ("qq", "c", "rs"))
            outs = [
                build(pq, f"{tmp}/sz_{name}_qq"),
                ["clang", "-O3", pc, "-o", f"{tmp}/sz_{name}_c"],
                [*RUST_OPT, pr, "-o", f"{tmp}/sz_{name}_r"],
                [*rust_lto, pr, "-o", f"{tmp}/sz_{name}_rs"],
            ]
            for cmd in outs:
                run(cmd)
                check_product(cmd[0], cmd[-1], "hello" if name == "hello" else CHECKSUMS[name])
            sizes = [f"{product_size(cmd[-1]):,}" for cmd in outs]
            print(f"| `{name}` | " + " | ".join(sizes) + " |")
        print("\nSizes cover the output files only. Shared libraries are excluded.\n")

        print("## 5. BPE `o200k_base` Token Count\n")
        toks = count_tokens(compiler, programs)
        if toks is None:
            print("_Skipped (requires Node and `js-tiktoken`)._\n")
        else:
            print("The first three counts use the compiled sources, including comments. "
                  "The last shows how formatting the same qq code changes its count.\n")
            print("| Benchmark | qq | Rust | C | `qq fmt --pretty` |")
            print("|---|---:|---:|---:|---:|")
            for name, row in toks.items():
                print(f"| `{name}` | " + " | ".join(map(str, row)) + " |")
            print("| Total | " + " | ".join(str(sum(col)) for col in zip(*toks.values())) + " |\n")

        if args.targets:
            print("## Additional compiler targets\n")
            print("For these builds we check that each invocation writes a nonempty file.\n")
            print("| Source | Operation | Runs after one warmup | Median (ms) | Min (ms) |\n|---|---|---:|---:|---:|")
            targets = (other, "wasm32")
            for title, sources, tag, _ in workloads:
                pq, lines = sources["qq"]
                cmds = {"check": [compiler, "check", pq]}
                for target in targets:
                    cmds[f"build --release -t {target}"] = build(pq, f"{tmp}/{tag}_{target}", target)
                results = bench_builds(cmds, None, runs=rounds, warmup=1)
                for label, (med, mn, _) in results.items():
                    print(f"| {title} ({lines} lines) | `{label}` | {rounds} | {med:.2f} | {mn:.2f} |")
            print(f"\n| Target | Peak RSS for {s5['qq'][1]} lines (bytes) | hello (bytes) | mix_work (bytes) |")
            print("|---|---:|---:|---:|")
            for target in targets:
                binary = f"{tmp}/rss_{target}"
                rss = peak_rss(build(s5["qq"][0], binary, target))
                if rss is not None or Path(binary).is_file():
                    product_size(binary)
                sizes = []
                for name in ("hello", "mix_work"):
                    out = f"{tmp}/sz_{name}_{target}"
                    run(build(f"{tmp}/sz_{name}.qq", out, target))
                    sizes.append(f"{product_size(out):,}")
                peak = f"{rss:,}" if rss is not None else "—"
                print(f"| `{target}` | {peak} | " + " | ".join(sizes) + " |")


if __name__ == "__main__":
    main()
