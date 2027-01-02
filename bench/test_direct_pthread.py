#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise hosted Linux workers with libc TLS and pthread cleanup."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from test_direct_elf_image import LOADERS

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux")
PLAIN = '''\
extern "__errno_location" errno_slot() *i32 uses mem
extern "__errno_location" errno_alias() *i32 uses mem
extern "close" close_bad(fd i32) i32 uses io mem

worker(raw uint) uses io mem:
 done=raw as *bool
 slot=errno_slot()
 *done=close_bad(-1)==-1&&errno_alias()==slot&&*errno_slot()==9

main() uses io sync mem panic:
 assert(thread_join(0)==-1&&thread_spawn(0,0)==0)
 parent=errno_slot()
 assert(errno_alias()==parent)
 done=false
 h=thread_spawn(worker,(&done) as uint)
 assert(h!=0&&thread_join(h)==0&&done&&errno_slot()==parent)
 puts("joined")
'''

DEFAULTS = '''\
struct Attr: data uint[8]
extern pthread_self() uint uses mem
extern pthread_getattr_np(tid uint,a *Attr) i32 uses mem
extern pthread_attr_init(a *Attr) i32 uses mem
extern pthread_attr_setdetachstate(a *Attr,s i32) i32 uses mem
extern pthread_attr_setguardsize(a *Attr,n uint) i32 uses mem
extern pthread_attr_getdetachstate(a *Attr,s *i32) i32 uses mem
extern pthread_attr_getguardsize(a *Attr,n *uint) i32 uses mem
extern pthread_setattr_default_np(a *Attr) i32 uses mem
extern pthread_attr_destroy(a *Attr) i32 uses mem

worker(raw uint) uses mem panic sync:
 a=Attr{}
 state=0 as i32
 guard=0 as uint
 assert(pthread_getattr_np(pthread_self(),&a)==0)
 assert(pthread_attr_getdetachstate(&a,&state)==0&&state==0)
 assert(pthread_attr_getguardsize(&a,&guard)==0&&guard!=0)
 assert(pthread_attr_destroy(&a)==0)
 atomic_store(raw as *uint,1)

main() uses io mem panic sync:
 a=Attr{}
 assert(pthread_attr_init(&a)==0)
 assert(pthread_attr_setdetachstate(&a,1)==0)
 assert(pthread_attr_setguardsize(&a,0)==0)
 assert(pthread_setattr_default_np(&a)==0)
 assert(pthread_attr_destroy(&a)==0)
 ready=0 as uint
 h=thread_spawn(worker,(&ready) as uint)
 assert(h!=0)
 // Check the worker is joinable before attempting to join it.
 while atomic_load(&ready)==0: _=0
 assert(thread_join(h)==0)
 puts("joined")
'''

SIGNALS = '''\
struct Stack: sp uint,flags,pad i32,size uint
struct Job: key word,done bool,parent *i32,stack *uint

extern "__errno_location" errno_slot() *i32 uses mem
extern sigaltstack(stack,old *Stack) i32 uses mem
extern pthread_key_create(key *word,finish fn(*Job)) i32 uses mem
extern pthread_setspecific(key word,value *Job) i32 uses mem
extern pthread_key_delete(key word) i32 uses mem
extern "raise" send_signal(sig i32) i32 uses io mem

alt_stack() uint uses mem panic:
 ss=Stack{}
 assert(sigaltstack(0 as *Stack,&ss)==0&&ss.flags==0&&ss.size==128*1024)
 ss.sp

// The worker's stack must still handle signals during pthread cleanup.
finish(job *Job) uses io mem panic:
 assert(*errno_slot()==217&&alt_stack()==*job.stack)
 assert(send_signal(15)==0)
 job.done=true

worker(raw uint) uses alloc mem panic:
 job=raw as *Job
 job.stack=alloc(8) as *uint
 *job.stack=alt_stack()
 slot=errno_slot()
 assert(slot!=job.parent&&pthread_setspecific(job.key,job)==0)
 *slot=217

mark(raw uint) uses mem:
 done=raw as *bool
 *done=true

mark_retry(raw uint) uses sync mem: atomic_store(raw as *uint,1)

main() uses io alloc sync mem panic:
 if args_len()==2:
  assert(signal_install()!=0)
  ran=0 as uint
  assert(thread_spawn(mark_retry,(&ran) as uint)==0&&atomic_load(&ran)==0)
  h=thread_spawn(mark_retry,(&ran) as uint)
  assert(h!=0&&thread_join(h)==0&&atomic_load(&ran)==1)
  puts("retry")
  return
 // Check the main thread and worker agree without delivering a signal.
 if args_len()>1:
  ok=signal_install()
  assert(signal_install()==ok&&signal_take()==0)
  done=false
  h=thread_spawn(mark,(&done) as uint)
  if h!=0: assert(thread_join(h)==0)
  assert(done==(h!=0)&&done==(ok!=0))
  print_u(ok)
  return
 assert(signal_install()!=0)
 job=Job{parent=errno_slot()}
 assert(pthread_key_create(&job.key,finish)==0)
 h=thread_spawn(worker,(&job) as uint)
 assert(h!=0&&thread_join(h)==0)
 assert(job.done&&*job.stack!=alt_stack()&&signal_take()==15)
 free(job.stack as *byte)
 assert(pthread_key_delete(job.key)==0)
 puts("joined")
'''


# Register stacks in a constructor and the new thread before qq starts.
# Comparing the pointer catches replacement even when the size happens to match.
PRIOR = r'''
#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <sys/auxv.h>
#include <unistd.h>

static _Thread_local _Alignas(16) char storage[128 * 1024];
static size_t size = sizeof storage;
static unsigned long minimum;
static int probe;
static int retry, joined;
static _Atomic unsigned created;
static _Thread_local size_t installed_size;
static _Thread_local int lookups;
static void *(*worker)(void *);

unsigned long getauxval(unsigned long key) {
    if (probe && key == AT_MINSIGSTKSZ) {
        lookups++;
#ifdef __x86_64__
        // Exercise the startup code that saves the loader's finalizer across this call.
        __asm__ volatile("xor %%r9d, %%r9d" ::: "r9", "cc");
#endif
        return minimum;
    }
    __typeof__(getauxval) *next = dlsym(RTLD_NEXT, "getauxval");
    return next(key);
}

static void install(size_t width) {
    if (!width) return;
    stack_t s = {.ss_sp = storage, .ss_size = width};
    if (sigaltstack(&s, NULL)) abort();
    installed_size = width;
}

__attribute__((constructor)) static void prepare(int argc, char **argv) {
    if (argc > 1) {
        sigset_t all;
        if (sigfillset(&all) || pthread_sigmask(SIG_BLOCK, &all, NULL)) abort();
        probe = 1;
    }
    if (argc == 2) {
        retry = 1;
        minimum = 6144;
    } else if (argc == 3) {
        minimum = strtoul(argv[1], NULL, 10);
        size = strtoul(argv[2], NULL, 10);
        if (size > sizeof storage) abort();
    }
    install(size);
}

static void check_stack(void) {
    stack_t s;
    if (probe) {
        sigset_t mask;
        if (lookups != 1 || pthread_sigmask(SIG_BLOCK, NULL, &mask)) abort();
        if (!sigismember(&mask, SIGINT) || !sigismember(&mask, SIGTERM) || !sigismember(&mask, SIGHUP)) abort();
    }
    if (sigaltstack(NULL, &s)) abort();
    if (installed_size) {
        if (s.ss_sp != storage || s.ss_size != installed_size || s.ss_flags) abort();
    } else if (minimum > sizeof storage - 32) {
        if (s.ss_flags != SS_DISABLE) abort();
    } else if (!s.ss_sp || s.ss_size != sizeof storage || s.ss_flags) abort();
    if (write(2, "kept\n", 5) != 5) abort();
}

// Main runs the finalizer after both the failed worker and its replacement have been joined.
__attribute__((destructor)) static void check(void) {
    if (retry && (atomic_load_explicit(&created, memory_order_relaxed) != 2 || joined != 2)) abort();
    check_stack();
}

static void *enter(void *arg) {
    unsigned attempt = atomic_fetch_add_explicit(&created, 1, memory_order_relaxed);
    install(retry && attempt == 0 ? minimum + 31 : size);
    void *result = worker(arg);
    check_stack();
    return result;
}

int pthread_create(pthread_t *tid, const pthread_attr_t *attr, void *(*start)(void *), void *arg) {
    __typeof__(pthread_create) *create = dlsym(RTLD_NEXT, "pthread_create");
    if (!create) abort();
    if (!worker) worker = start;
    if (worker != start) abort();
    return create(tid, attr, enter, arg);
}

int pthread_join(pthread_t tid, void **result) {
    __typeof__(pthread_join) *join = dlsym(RTLD_NEXT, "pthread_join");
    if (!join) abort();
    int status = join(tid, result);
    if (retry && !status) joined++;
    return status;
}
'''

# A missing minimum requires a full stack. A reported frame needs 32 extra bytes.
PRIOR_CASES = (
    ((), b"joined\n"),
    # A zero width leaves the thread without a prior stack.
    ((131041, 0), b"0\n"),
    ((131040, 0), b"1\n"),
    ((0, 0), b"1\n"),
    ((2**64 - 1, 0), b"0\n"),
    ((0, 131071), b"0\n"),
    ((0, 131072), b"1\n"),
    ((6144, 6175), b"0\n"),
    ((6144, 6176), b"1\n"),
    ((6144, 6177), b"1\n"),
    ((2**64 - 1, 131072), b"0\n"),
)


def prior_stack(target, runner, work, required):
    # Only the test library needs a C compiler. All qq builds use an empty PATH.
    cc = shutil.which(target + "-gnu-gcc") or (not runner and shutil.which("cc"))
    if not cc:
        if required:
            raise RuntimeError(f"need {target}-gnu-gcc for the alternate stack fixture")
        print(f"SKIP {target} prior alternate stack fixture without a C compiler")
        return None
    cmd = [cc, "-std=c11", "-O2", "-fPIC", "-shared", "-pthread", "-x", "c", "-", "-ldl", "-o", "libprior.so"]
    subprocess.run(cmd, cwd=work, input=PRIOR.encode(), timeout=30, check=True)
    return "./libprior.so"


def runner_for(target, sysroot):
    runner = direct_runner(target, ROOT, test_driver=True)
    loader = LOADERS[target].lstrip("/")
    if runner is not None and not ((sysroot if runner else Path("/")) / loader).is_file():
        return None
    return (*runner, "-L", sysroot) if runner else runner


def exercise(qq, target, runner, work, required):
    work.mkdir()
    empty = work / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    prior = prior_stack(target, runner, work, required) if runner is not None else None
    for case, text in (("plain", PLAIN), ("signals", SIGNALS), ("defaults", DEFAULTS)):
        source = work / (case + ".qq")
        source.write_text(text, encoding="utf-8")
        for index, flags in enumerate(((), ("--release",), ("-g",), ("--release", "-g"))):
            exe = work / f"{case}{index}"
            proof = exe.with_suffix(".json")
            command = [qq, "build", "-t", target, *flags, "--verify-output", "--receipt", proof, "-o", exe, source]
            subprocess.run(command, cwd=work, env=settings, check=True, timeout=45)
            verified_artifact(proof.read_bytes(), exe, target, "--release" in flags)
            data = exe.read_bytes()
            symbols = (b"libpthread.so.0", b"pthread_create", b"pthread_join",
                       b"pthread_attr_init", b"pthread_attr_destroy")
            for symbol in symbols:
                if symbol + b"\0" not in data:
                    raise AssertionError((target, case, flags, symbol))
            if (b"getauxval\0" in data) != (case == "signals"):
                raise AssertionError((target, case, flags, "getauxval"))
            if runner is not None:
                run = subprocess.run([*runner, exe], cwd=work, env=settings, capture_output=True, timeout=15)
                if (run.returncode, run.stdout, run.stderr) != (0, b"joined\n", b""):
                    raise AssertionError((target, case, flags, run))
                if prior and case == "signals":
                    cmd, child = ([*runner, "-E", f"LD_PRELOAD={prior}"], settings) if runner else (
                        [], dict(settings, LD_PRELOAD=prior))
                    for args, output in (*PRIOR_CASES, (("worker-retry",), b"retry\n")):
                        argv = [*cmd, exe, *map(str, args)]
                        kept = subprocess.run(argv, cwd=work, env=child, capture_output=True, timeout=15)
                        count = 3 if output == b"retry\n" else 2
                        if (kept.returncode, kept.stdout, kept.stderr) != (0, output, b"kept\n" * count):
                            raise AssertionError((target, flags, args, kept))
    if runner is None:
        print(f"PASS {target} pthread imports and receipts, SKIP execution without a glibc runner")
    else:
        print(f"PASS {target} worker TLS, joinability, stack guards, signals and cleanup in all four modes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=LOADERS, action="append")
    parser.add_argument("--require-emu", action="store_true", help="require execution on every selected target")
    for target in LOADERS:
        parser.add_argument(f"--{target.split('-')[0]}-sysroot", type=Path, default=Path(f"/usr/{target}-gnu"))
    args = parser.parse_args()
    if sys.platform != "linux":
        if args.require_emu:
            parser.error("hosted pthread execution requires Linux")
        print("SKIP hosted pthread regression requires Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq-direct-pthread-") as directory:
        for target in dict.fromkeys(args.target or TARGETS):
            sysroot = getattr(args, target.split("-")[0] + "_sysroot")
            runner = runner_for(target, sysroot.resolve())
            if runner is None and args.require_emu:
                parser.error(f"{target} needs a native glibc loader or QEMU with a glibc sysroot")
            exercise(args.qq.resolve(), target, runner, Path(directory).resolve() / target, args.require_emu)


if __name__ == "__main__":
    main()
