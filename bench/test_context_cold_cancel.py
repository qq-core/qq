#!/usr/bin/env python3
"""Check that cold cancellation and watches without a cancellation source skip the tree mutex."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

SOURCE = """import std/context
import std/par
import std/sync

extern probe_watch() uses io
extern probe_wait_parked() uses io
extern probe_start() uses io
extern probe_count() u32 uses io

wait(ctx context.Context) uses io alloc sync:
 trust {probe_watch()}
 ctx.wait_cancelled()

main() int uses io alloc sync:
 use bg=context.background()
 use root=context.with_cancel(&bg)
 use ready=par.shared(sync.chan<byte>(1))
 use cold=context.with_cancel(&root)
 use live=context.with_cancel(&root)
 worker=par.go_void(wait,live.clone()) !_: return 2
 trust {probe_wait_parked()}
 trust {probe_start()}
 cold.cancel()
 watch=context.watch_cancel(&bg,&ready)
 refs=ready.strong_count()
 watch.close()
 locks=trust {probe_count()}
 trust {probe_start()}
 live.cancel()
 live_locks=trust {probe_count()}
 worker.join()
 if refs!=1: return 4
 if live_locks==0||!cold.is_canceled()||!live.is_canceled()||root.is_canceled(): return 3
 print_u(locks as uint)
 0
"""

SHIM = """#include <pthread.h>

static pthread_mutex_t monitor = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static int parked;
static _Thread_local int watching, recording;
static _Thread_local unsigned locks;

int __real_pthread_mutex_lock(pthread_mutex_t *mutex);
int __real_pthread_cond_wait(pthread_cond_t *condition, pthread_mutex_t *mutex);

int __wrap_pthread_mutex_lock(pthread_mutex_t *mutex) {
    if (recording) ++locks;
    return __real_pthread_mutex_lock(mutex);
}

int __wrap_pthread_cond_wait(pthread_cond_t *condition, pthread_mutex_t *mutex) {
    if (watching) {
        __real_pthread_mutex_lock(&monitor);
        parked = 1;
        pthread_cond_signal(&changed);
        pthread_mutex_unlock(&monitor);
    }
    return __real_pthread_cond_wait(condition, mutex);
}

void probe_watch(void) { watching = 1; }

void probe_wait_parked(void) {
    __real_pthread_mutex_lock(&monitor);
    while (!parked) __real_pthread_cond_wait(&changed, &monitor);
    pthread_mutex_unlock(&monitor);
}

void probe_start(void) { recording = 1; locks = 0; }
unsigned probe_count(void) { recording = 0; return locks; }
"""


def check(compiler, cc, std):
    with tempfile.TemporaryDirectory(prefix="qq_context_cold_") as work:
        # Put the probe in the same package as watch_cancel.
        folder = Path(work)
        for module in std.glob("*.qq"):
            shutil.copyfile(module, folder / module.name)
        source, c_file, shim, binary = (folder / name for name in ("main.qq", "main.c", "shim.c", "probe"))
        source.write_text(SOURCE, encoding="utf-8")
        shim.write_text(SHIM, encoding="utf-8")
        settings = dict(os.environ, QQ_STD=str(folder))
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", c_file, source],
                       env=settings, cwd=folder, check=True, timeout=60)
        subprocess.run([cc, "-std=c11", "-O2", "-pthread", c_file, shim,
                        "-Wl,--wrap=pthread_mutex_lock", "-Wl,--wrap=pthread_cond_wait", "-o", binary],
                       cwd=folder, check=True, timeout=60)
        run = subprocess.run([binary], capture_output=True, text=True, timeout=20)
        if run.returncode or run.stdout != "0\n" or run.stderr:
            raise ValueError(f"{compiler.name} cold cancel or watch exited {run.returncode}, "
                             f"lock count {run.stdout.strip()!r}, stderr {run.stderr!r}")
        print(f"PASS {compiler.name} cold cancel and background watch skip the tree mutex")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        print("SKIP pthread linker wrapping requires Linux")
        return 0
    try:
        for compiler in (args.qq, args.qqc):
            if compiler is not None:
                check(compiler.resolve(), args.cc, args.std.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAIL context cold cancel {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
