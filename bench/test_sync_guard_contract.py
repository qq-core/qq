#!/usr/bin/env python3
"""Check the synchronization effect boundary with both compilers."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RAW = """import std/sync

lock(m *sync.Mutex) uses sync: m.lock()
unlock(m *sync.Mutex) uses sync: m.unlock()
wait(c *sync.Cond,m *sync.Mutex) uses sync: c.wait(m)
wait_timeout(c *sync.Cond,m *sync.Mutex) bool uses sync: c.wait_timeout(m,1)
rlock(r *sync.RwLock) uses sync: r.rlock()
runlock(r *sync.RwLock) uses sync: r.runlock()
wlock(r *sync.RwLock) uses sync: r.wlock()
wunlock(r *sync.RwLock) uses sync: r.wunlock()
"""
RAW_METHODS = (
    "Mutex.lock", "Mutex.unlock", "Cond.wait", "Cond.wait_timeout",
    "RwLock.rlock", "RwLock.runlock", "RwLock.wlock", "RwLock.wunlock",
)
GUARDED = """import std/sync

wait(c *sync.Cond,m *sync.Mutex) uses sync:
 use g=m.guard()
 c.park(&g)
 _=c.park_timeout(&g,1)

read(r *sync.RwLock) uses sync:
 use g=r.rguard()

write(r *sync.RwLock) uses sync:
 use g=r.wguard()
"""
PRIVATE = """import std/sync

acquire(m *sync.Mutex) uses sync: m.acquire()
release(m *sync.Mutex) uses sync: m.release()
park(c *sync.Cond,m *sync.Mutex) uses sync: c.park_locked(m)
timed(c *sync.Cond,m *sync.Mutex) bool uses sync: c.park_timeout_locked(m,1)
ensure(c *sync.Cond) uses alloc sync: c.ensure()
wake(c *sync.Cond) uses sync: c.wake_all_if_live()
locked(g *sync.MutexGuard) const *sync.Mutex uses sync: g._locked()
"""
PRIVATE_ERRORS = (
    "'acquire' is private to package of 'sync'",
    "'release' is private to package of 'sync'",
    "'park_locked' is private to package of 'sync'",
    "'park_timeout_locked' is private to package of 'sync'",
    "'ensure' is private to package of 'sync'",
    "'wake_all_if_live' is private to package of 'sync'",
    "'_locked' is private to module 'sync'",
)
SEND = """import std/par
import std/sync

release_on_worker(g sync.MutexGuard) uses sync: g.close()
handoff(m *sync.Mutex) uses alloc sync:
 g=m.guard()
 _=par.go_void(release_on_worker,g) !thread: return
"""


def check(compiler, source, program, want):
    source.write_text(program)
    result = subprocess.run(
        [compiler, "check", "--json", source], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std")), capture_output=True,
        text=True, timeout=30,
    )
    if result.returncode != int(bool(want)) or result.stderr:
        raise AssertionError((compiler, source.name, result.returncode, result.stdout, result.stderr))
    data = json.loads(result.stdout)
    got = Counter((row["code"], row.get("origin", {}).get("reason", row["msg"]))
                  for row in data.get("errors", ()))
    if data.get("ok") is not (not want) or got != Counter(want):
        raise AssertionError((compiler, source.name, got, want))


def check_raw_once(qq, tmp):
    # Raw targets have atomics but no timer. Only the SDK backoff may use a processor hint.
    once, other = tmp / "once.qq", tmp / "sync_pool.qq"
    once.write_text("""import std/sync

main() int uses sync:
 o=sync.once()
 if !o.begin(): return 1
 o.finish()
 if o.begin(): 2 else: 0
""")
    other.write_text("""_wait_hint(ns uint) uses sync: sleep_ns(ns)
main() uses sync: _wait_hint(1)
""")
    for target in ("x86_64-raw", "aarch64-raw", "riscv64-raw"):
        for source in (once, other):
            out = tmp / f"{target}-{source.stem}.bin"
            result = subprocess.run(
                [qq, "build", "-t", target, "--release", "--no-installed-sdk", "-o", out, source],
                cwd=tmp, env=dict(os.environ, QQ_STD=str(ROOT / "std")), capture_output=True, timeout=30,
            )
            if source == once:
                if result.returncode or result.stderr or not out.read_bytes():
                    raise AssertionError((target, source, result))
            elif result.returncode != 1 or b"does not support OS runtime" not in result.stderr or out.exists():
                raise AssertionError((target, source, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    missing_mem = [("E105", f"calling 'sync.{method}' requires mem") for method in RAW_METHODS]
    private = [("E113", msg) for msg in PRIVATE_ERRORS]
    send = [("E134", "'par.go_void' requires a Send type argument, got 'MutexGuard'")]
    with tempfile.TemporaryDirectory() as tmp:
        check_raw_once(args.qq.resolve(), Path(tmp))
        for compiler in (args.qq.resolve(), args.qqc.resolve()):
            cases = (
                ("raw", RAW, missing_mem),
                ("raw_mem", RAW.replace("uses sync", "uses mem sync"), []),
                ("guarded", GUARDED, []),
                ("private", PRIVATE, private),
                ("send", SEND, send),
            )
            for name, program, expected in cases:
                check(compiler, Path(tmp) / f"{name}.qq", program, expected)
            print(f"PASS {compiler.name} synchronization contracts ({len(cases)} cases)")


if __name__ == "__main__":
    main()
