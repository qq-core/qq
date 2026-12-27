#!/usr/bin/env python3
"""Exercise timed condition waits for timeout, wakeup, and null handles."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner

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

WASI_PROGRAM = """main() int uses mem sync:
 if cond_wait_timeout(0,0,1): return 1
 return 0
"""

def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60)


def build_c11(compiler: Path, cc: str, temp: Path, wine: Path | None) -> None:
    env = {**os.environ, "QQ_STD": str(ROOT / "std")}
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
        built = subprocess.run(
            [str(compiler), "build", "--release", "-t", "c11", "-o", str(generated), str(source)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )
        assert built.returncode == 0, (compiler, name, built.stdout, built.stderr)
        linked = run([*link, str(generated), "-o", str(binary)], ROOT)
        assert linked.returncode == 0, (compiler, name, linked.stdout, linked.stderr)
        result = run([*runner, str(binary)], ROOT)
        assert result.returncode == 0, (compiler, name, result.returncode, result.stdout, result.stderr)


def build_direct(compiler: Path, target: str, runner: tuple[str, ...], temp: Path) -> Path:
    source = temp / f"cond_wait_timeout_{compiler.stem}_{target}.qq"
    binary = source.with_suffix("")
    source.write_text(PROGRAM, encoding="utf-8")
    env = {**os.environ, "QQ_STD": str(ROOT / "std")}
    built = subprocess.run(
        [str(compiler), "build", "--release", "--verify-output", "-t", target,
         "-o", str(binary), str(source)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert built.returncode == 0, (compiler, target, built.stdout, built.stderr)
    result = run([*runner, str(binary)], ROOT)
    assert result.returncode == 0, (compiler, target, result.returncode, result.stdout, result.stderr)
    return binary


def assert_wasi_rejects_timeout(compiler: Path, temp: Path) -> None:
    source = temp / f"cond_wait_timeout_{compiler.stem}_wasi.qq"
    output = source.with_suffix(".wasm")
    source.write_text(WASI_PROGRAM, encoding="utf-8")
    env = {**os.environ, "QQ_STD": str(ROOT / "std")}
    result = subprocess.run(
        [str(compiler), "build", "--release", "-t", "wasm32-wasi", "-o", str(output), str(source)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode != 0, (compiler, result.stdout, result.stderr)
    assert "wasm32-wasi" in result.stdout + result.stderr, (compiler, result.stdout, result.stderr)


def assert_raw_rejects_timeout(compiler: Path, temp: Path) -> None:
    source = temp / f"cond_wait_timeout_{compiler.stem}_raw.qq"
    output = source.with_suffix("")
    source.write_text(WASI_PROGRAM, encoding="utf-8")
    env = {**os.environ, "QQ_STD": str(ROOT / "std")}
    result = subprocess.run(
        [str(compiler), "build", "--release", "-t", "x86_64-raw", "-o", str(output), str(source)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode != 0, (compiler, result.stdout, result.stderr)
    assert "unsupported builtin cond_wait_timeout" in result.stdout + result.stderr, (compiler, result.stdout, result.stderr)


def check_interp(compiler: Path, threaded: bool) -> None:
    fixtures = ROOT / "tests/qq"
    result = run([
        str(compiler), "test", "-t", "interp", "--json",
        str(fixtures / "sync_cond_timeout.qq"),
        str(fixtures / "sync_cond_timeout_interpreters.qq"),
    ], ROOT)
    assert result.returncode == 0, (compiler, result.stdout, result.stderr)
    report = json.loads(result.stdout)
    # Stage 0 runs both single-guest cases and skips the two worker cases.
    assert report["failed"] == 0 and report["passed"] == (4 if threaded else 2), (compiler, report)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", default="clang")
    parser.add_argument("--c11-wine", type=Path, help="Run C11 executables under Wine with a MinGW --cc")
    parser.add_argument("--targets", nargs="*", default=["x86_64-linux", "aarch64-linux", "riscv64-linux"])
    args = parser.parse_args()
    compilers = tuple(dict.fromkeys((args.qq.resolve(), args.qqc.resolve())))
    wine = args.c11_wine.resolve() if args.c11_wine else None
    with tempfile.TemporaryDirectory(prefix="qq_cond_timeout_") as directory:
        temp = Path(directory)
        for compiler in compilers:
            threaded = compiler == args.qq.resolve()
            check_interp(compiler, threaded)
            build_c11(compiler, args.cc, temp, wine)
            if threaded:
                assert_wasi_rejects_timeout(compiler, temp)
                assert_raw_rejects_timeout(compiler, temp)
                for target in args.targets:
                    runner = direct_runner(target, ROOT)
                    if runner is None:
                        print(f"SKIP {compiler.name} {target}: no direct runner")
                        continue
                    build_direct(compiler, target, runner, temp)
                targets = ", ".join(args.targets) or "none"
                print(f"PASS {compiler.name} interpreter, C11 and direct targets {targets}")
            else:
                print(f"PASS {compiler.name} interpreter and C11")


if __name__ == "__main__":
    main()
