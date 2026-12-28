#!/usr/bin/env python3
"""Exercise timed condition waits for timeout, wakeup, and null handles."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import canonical_target, direct_runner, matches_target, source_facts, unique_fields
from direct_linux import TARGETS
from verify_receipts import build_probe, build_receipt

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """struct State: mu,cv,ready,woke uint

_waiter(raw uint) uses mem sync:
 s=raw as *State
 mutex_lock(s.mu)
 atomic_store(&s.ready,1)
 if cond_wait_timeout(s.cv,s.mu,0xffffffffffffffff): atomic_store(&s.woke,1) else: atomic_store(&s.woke,2)
 mutex_unlock(s.mu)

main() int uses alloc mem sync:
 mu=mutex_new()
 cv=cond_new()
 mutex_lock(mu)
 timed=true
 attempts=0
 while timed&&attempts<100:
  timed=cond_wait_timeout(cv,mu,1)
  attempts+=1
 null_cv=cond_wait_timeout(0,mu,1)
 mutex_unlock(mu)
 null_mu=cond_wait_timeout(cv,0,1)
 if timed||null_cv||null_mu: return 1
 s=State{mu=mu cv=cv ready=0 woke=0}
 h=thread_spawn(_waiter,(&s) as uint)
 if h==0: return 2
 while atomic_load(&s.ready)==0: _=0
 mutex_lock(mu)
 cond_signal(cv)
 mutex_unlock(mu)
 if thread_join(h)!=0: return 3
 if atomic_load(&s.woke)!=1: return 4+atomic_load(&s.woke)
 cond_free(cv)
 mutex_free(mu)
 0
"""

TRAP_GATE_PROGRAM = """main() int uses mem sync:
 if cond_wait_timeout(0,0,1): return 1
 return 0
"""

UNTIMED_PROGRAM = """main() int uses mem sync:
 cond_wait(0,0)
 return 0
"""

INIT_ONLY_PROGRAM = """main() int uses alloc mem sync:
 cv=cond_new()
 cond_free(cv)
 return 0
"""

def run(command, settings):
    return subprocess.run(command, cwd=ROOT, env=settings, capture_output=True, text=True, timeout=60)


def require_success(result, label):
    if result.returncode:
        raise ValueError(f"{label} returned {result.returncode}: {result.stdout!r} {result.stderr!r}")


def build_c11(compiler: Path, cc: str, temp: Path, wine: Path | None, settings) -> None:
    link = [cc, "-std=c11", "-O2", "-pthread"]
    runner = (str(wine),) if wine else ()
    if wine:
        link.append("-static")
    suffix = ".exe" if wine or os.name == "nt" else ""
    programs = (
        ("timeout", PROGRAM), ("trap_gate", TRAP_GATE_PROGRAM),
        ("untimed", UNTIMED_PROGRAM), ("init_only", INIT_ONLY_PROGRAM),
    )
    for name, program in programs:
        source = temp / f"cond_{name}_{compiler.stem}.qq"
        generated = source.with_suffix(".c")
        binary = source.with_suffix(suffix)
        source.write_text(program, encoding="utf-8")
        label = f"{compiler.name} C11 {name}"
        built = run([compiler, "build", "--release", "-t", "c11", "-o", generated, source], settings)
        require_success(built, f"{label} build")
        require_success(run([*link, generated, "-o", binary], settings), f"{label} link")
        require_success(run([*runner, binary], settings), f"{label} run")


def check_direct(compiler, temp, targets, settings):
    source = temp / "cond_wait_timeout.qq"
    source.write_text(PROGRAM, encoding="utf-8")
    probe = None
    references = {}
    for requested in targets:
        target = canonical_target(requested)
        runner = direct_runner(target, ROOT)
        if runner is None:
            print(f"SKIP {compiler.name} {target}: no direct runner")
            continue
        if probe is None:
            probe = build_probe(compiler, ROOT, temp, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        for profile in ("dev", "release"):
            release = profile == "release"
            label = f"{target} {profile}"
            binary = temp / f"{target}-{profile}"
            receipt = build_receipt(compiler, probe, target, source, binary, settings, release=release, cwd=ROOT)
            if receipt["release"] is not release:
                raise ValueError(f"{label}: wrong receipt profile")
            data = binary.read_bytes()
            if not matches_target(data, target):
                raise ValueError(f"{label}: wrong executable format or CPU")
            references[profile] = source_facts(receipt, references.get(profile), source, target)
            plain = binary.with_suffix(".plain")
            flags = ["--release"] if release else []
            built = run([compiler, "build", *flags, "-t", target, "-o", plain, source], settings)
            require_success(built, f"{label} ordinary build")
            if data != plain.read_bytes():
                raise ValueError(f"{label}: --verify-output changed the artifact")
            result = run([*runner, binary], settings)
            if (result.returncode, result.stdout, result.stderr) != (0, "", ""):
                raise ValueError(f"{label}: unexpected synchronization result {result!r}")
            print(f"PASS {label}: timed condition waits and verifier receipt replay")


def check_unsupported(compiler, temp, target, reason, settings):
    source = temp / "unsupported_timeout.qq"
    output = temp / target
    source.write_text(TRAP_GATE_PROGRAM, encoding="utf-8")
    result = run([compiler, "build", "--release", "-t", target, "-o", output, source], settings)
    if result.returncode == 0 or reason not in result.stdout + result.stderr or output.exists():
        raise ValueError(f"{compiler.name} {target}: unexpected rejection result {result!r}")


def check_interp(compiler: Path, threaded: bool, settings) -> None:
    fixtures = ROOT / "tests/qq"
    waits = str(fixtures / "sync_cond_timeout.qq")
    poll = str(fixtures / "sync_cond_timeout_interpreters.qq")
    result = run([compiler, "test", "-t", "interp", "--json", waits, poll], settings)
    require_success(result, f"{compiler.name} interpreter tests")
    report = json.loads(result.stdout, object_pairs_hook=unique_fields)
    # Stage 0 skips only the two worker cases. A swapped skip still gives the correct totals.
    guest = True, False
    worker = threaded, not threaded
    expected = {
        (waits, "condition timeout returns false for zero and finite waits"): guest,
        (waits, "condition signal wakes a predicate loop and reacquires the mutex"): worker,
        (poll, "condition wait returns false for each null handle"): guest,
        (poll, "condition timeout makes progress during a guest poll"): worker,
    }
    passed = sum(ok for ok, _ in expected.values())
    counts = dict(total=len(expected), passed=passed, failed=0, skipped=len(expected) - passed)
    if not isinstance(report, dict) or not isinstance(report.get("cases"), list):
        raise ValueError(f"{compiler.name}: invalid interpreter test report")
    for field, count in counts.items():
        value = report.get(field, 0 if field == "skipped" else None)
        if type(value) is not int or value != count:
            raise ValueError(f"{compiler.name}: expected {field}={count}, got {value!r}")
    for case in report["cases"]:
        if not isinstance(case, dict) or not all(isinstance(case.get(k), str) for k in ("file", "name")):
            raise ValueError(f"{compiler.name}: invalid interpreter case {case!r}")
        ok, skipped = expected.pop((case["file"], case["name"]), (None, None))
        if ok is None or case.get("ok") is not ok or case.get("skipped", False) is not skipped:
            raise ValueError(f"{compiler.name}: unexpected interpreter case {case!r}")
    if expected:
        raise ValueError(f"{compiler.name}: missing interpreter tests {list(expected)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", default="clang")
    parser.add_argument("--c11-wine", type=Path, help="Run C11 executables under Wine with a MinGW --cc")
    parser.add_argument("--targets", nargs="*", default=TARGETS)
    args = parser.parse_args()
    selfhost = args.qq.resolve()
    compilers = tuple(dict.fromkeys((selfhost, args.qqc.resolve())))
    wine = args.c11_wine.resolve() if args.c11_wine else None
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_cond_timeout_") as directory:
        temp = Path(directory).resolve()
        for compiler in compilers:
            threaded = compiler == selfhost
            check_interp(compiler, threaded, settings)
            build_c11(compiler, args.cc, temp, wine, settings)
            if threaded:
                check_unsupported(compiler, temp, "wasm32-wasi", "wasm32-wasi", settings)
                check_unsupported(compiler, temp, "x86_64-raw", "unsupported builtin cond_wait_timeout", settings)
                check_direct(compiler, temp, args.targets, settings)
            print(f"PASS {compiler.name} interpreter and C11")


if __name__ == "__main__":
    main()
