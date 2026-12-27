"""Run the Linux reproduction and sanitizer suites concurrently in CI."""

from concurrent.futures import ThreadPoolExecutor
import os, subprocess, sys, time

env = {**os.environ, "QQ_STD": "std"}
cpus = os.cpu_count() or 4
j_san = max(2, min(6, cpus - 2))
j_sub = max(2, min(4, cpus // 2))
# LPT order: launch ASan+UBSan and repro_check first alongside dylib/TSan/.so on 8-vCPU runners.
suites = [
    ("torture_sanitizers", [
        sys.executable, "bench/torture_sanitizers.py",
        "--qq", "./bin/qq", "--qqc", "./target/release/qqc",
        "--suite", "stdlib,examples",
        "--examples-filter", "hello,ui_demo,kv_demo,serde_demo,dylib_math,ledger,frames,multi/main,interfaces",
        "-j", str(j_san),
    ]),
    ("repro_check", [sys.executable, "bench/repro_check.py", "--strict", "-j", str(j_sub)]),
    ("test_dylib", [sys.executable, "bench/test_dylib.py", "--qq", "./bin/qq", "-j", str(j_sub)]),
    ("torture_tsan", [
        sys.executable, "bench/torture_tsan.py",
        "--qq", "./bin/qq", "--qqc", "./target/release/qqc", "-j", str(j_sub),
    ]),
    ("verify_so", [sys.executable, "bench/ci_cross.py", "--verify-so", "--qq", "./bin/qq"]),
]
def run_suite(item):
    label, cmd = item
    t0 = time.monotonic()
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    return label, r.returncode, time.monotonic() - t0, r.stdout, r.stderr

with ThreadPoolExecutor(max_workers=len(suites)) as ex:
    results = list(ex.map(run_suite, suites))
failed = 0
for label, rc, dt, out, err in results:
    print(f"=== {label} ({dt:.2f}s, rc={rc}) ===")
    if out:
        print(out.rstrip())
    if err:
        print(err.rstrip(), file=sys.stderr if rc else sys.stdout)
    if rc != 0:
        failed += 1
if failed:
    sys.exit(1)
