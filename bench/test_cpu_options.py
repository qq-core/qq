#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare requested CPUs, actual Clang arguments and the resulting build receipts."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ARGS = '''import std/os
main() int uses io:
 if os.argc()!=3||os.argv(1)!="--cpu=bad"||os.argv(2)!="": return 7
 0
'''


def check(condition, context):
    if not condition:
        raise AssertionError(context)


def run_tests(qq, work, clang, levels, host_flag):
    calls = work / "calls"
    wrapper = work / "clang"
    wrapper.write_text(f"""#!{sys.executable}
import json, os, sys
with open({str(calls)!r}, "a") as log:
    print(json.dumps(sys.argv[1:]), file=log)
os.execv({clang!r}, [{clang!r}, *sys.argv[1:]])
""")
    wrapper.chmod(0o755)
    tmp = work / "temp"
    tmp.mkdir()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CACHE_DIR=str(work / "cache"),
                    TMPDIR=str(tmp), PATH=os.pathsep.join([str(work), *os.get_exec_path()]))
    (work / "entry.qq").write_text("main() int: 0\n")
    (work / "args.qq").write_text(ARGS)
    (work / "answer_test.qq").write_text('test "answer": assert(6*7==42)\n')
    (work / "lib.qq").write_text("pub twice(n i32) i32: n+n\n")
    result = work / "out"
    receipt = work / "receipt.json"

    def command(*argv, flag=None, recorded=False, reject=False):
        calls.write_text("")
        result.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        p = subprocess.run([qq, *argv], cwd=work, env=settings, capture_output=True, text=True, timeout=60)
        invocations = [json.loads(s) for s in calls.read_text().splitlines()]
        if reject:
            check(p.returncode and "--cpu" in p.stderr, (argv, p))
            check(not invocations and not result.exists() and not receipt.exists(), (argv, invocations))
            return
        check(p.returncode == 0, (argv, p))
        units = [a for a in invocations if "-std=c11" in a]
        probes = [a for a in units if "-emit-llvm" in a]
        check(len(units) > len(probes) and len(probes) == int(recorded and bool(flag)), (argv, units))
        for unit in units:
            actual = [a for a in unit if a.startswith(("-march=", "-mcpu="))]
            check(actual == ([flag] if flag else []), unit)
            if argv[0] == "test":
                check(unit.count("-g") == int("-g" in argv or "--debug" in argv), unit)
            check({"-ffp-contract=off", "-fno-strict-aliasing"}.issubset(unit), unit)
        return p.stdout

    def build(name, flag, *extra):
        cpu = ["--cpu=" + name] if name else []
        command("build", "--release", *extra, *cpu, "-o", "out", "--receipt", "receipt.json",
                "entry.qq", flag=flag, recorded=True)
        info = json.loads(receipt.read_text())
        check(info["target"] == "native" and result.stat().st_size, info)
        if not name:
            check(info.keys().isdisjoint({"cpu", "target_cpu", "target_features"}), info)
            return
        # Check effective features against an independent compilation of a different input.
        ir = subprocess.check_output([clang, "-x", "c", "-O3", flag, "-S", "-emit-llvm", "-o", "-", "-"],
                                     input="int fixture(int n) { return n + 1; }", text=True, cwd=work)
        effective = re.search(r'"target-cpu"="([^"]+)"', ir)[1]
        features = re.search(r'"target-features"="([^"]+)"', ir)[1].split(",")
        check(info["cpu"] == ("host" if name == "native" else name), info)
        check((info["target_cpu"], info["target_features"]) == (effective, features), info)
        return features

    build("", None, "-t", "native")
    features = [build(level, "-march=" + level) for level in levels]
    if len(features) > 1:
        check("+avx2" not in features[0] and "+avx2" in features[2], None)
    level = levels[0]
    flag = "-march=" + level
    build(level, flag, "--mir", "-t", "native")
    if host_flag:
        check(build("host", host_flag) == build("native", host_flag), None)
    option = "--cpu=" + level
    command("run", option, "args.qq", "--", "--cpu=bad", "", flag=flag)
    test = command("test", "--diff", "--json", option, "answer_test.qq", flag=flag)
    check(json.loads(test)["passed"] == 1, test)
    # With the interpreter first, only the comparison reaches Clang.
    for target, debug in (("interp", "-g"), ("native", "--debug")):
        test = command("test", "--diff", "-t", target, "--json", "--no-cache", debug, "answer_test.qq")
        check(json.loads(test)["passed"] == 1, test)
        leftovers = list(tmp.iterdir())
        check(not leftovers, (target, leftovers))
    bench = command("bench", "--json", "--warmup", "0", "--runs", "1", option,
                    "args.qq", "--", "--cpu=bad", "", flag=flag)
    report = json.loads(bench)
    check(report["target"] == "native" and report["cpu"] == level and report["ok"], report)
    for target in ("staticlib", "dylib"):
        command("build", "-t", target, "--release", option, "-o", "out", "lib.qq", flag=flag)
        check(result.stat().st_size, None)
    for flags in [("--cpu",), ("--cpu=",), ("--cpu=unsupported",), (option, option),
                  ("--cpu=host", "-t", "x86_64-linux"), ("-t", "wasm32", "--cpu=native"),
                  ("-t", "dll", option), (option, "-t", "c11"), ("-t", "interp", option)]:
        command("build", *flags, "--receipt", "receipt.json", "-o", "out", "entry.qq", reject=True)
    command("test", "--doc", option, "answer_test.qq", reject=True)
    command("bench", option, "--", "true", reject=True)
    command("bench", option, option, "entry.qq", reject=True)
    command("bench", option, "-t", "x86_64-linux", "entry.qq", reject=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    arch = platform.machine().lower()
    clang = shutil.which("clang")
    if arch in ("x86_64", "amd64"):
        levels, host = ("x86-64", "x86-64-v2", "x86-64-v3", "x86-64-v4"), "-march=native"
    elif arch in ("aarch64", "arm64"):
        levels, host = ("armv8-a",), "-mcpu=native"
    elif arch == "riscv64":
        levels, host = ("rv64gc",), None
    else:
        return print("SKIP no supported CPU level on this host")
    if not clang or sys.platform not in ("linux", "darwin") or (sys.platform == "darwin" and arch != "arm64"):
        return print("SKIP requires a supported Unix Clang host")
    with tempfile.TemporaryDirectory(prefix="qq_cpu_") as tmp:
        run_tests(args.qq.resolve(), Path(tmp), clang, levels, host)
    print("PASS native CPU options, Clang arguments, receipts and command boundaries")


if __name__ == "__main__":
    main()
