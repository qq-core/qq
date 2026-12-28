#!/usr/bin/env python3
"""Exercise first-use Metal and AppKit loader races on Linux through C11."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROBE = """import std/metal
import std/sync
import std/window

extern loader_setup(appkit, missing i32) uses io
extern loader_start_contender() uses io
extern loader_finish_contender() uses io
extern loader_owner_result(ok i32) uses io
extern loader_valid() i32 uses io

_probe(appkit bool) bool: if appkit: window.available() else: metal.available()
_owner(appkit uint): trust {loader_owner_result(_probe(appkit!=0) as i32)}

main() int uses io state sync panic:
 appkit=arg(1)=="appkit"
 missing=arg(2)=="missing"
 trust {loader_setup(appkit as i32,missing as i32)}
 if appkit: assert(metal.available())
 th=trust {sync.spawn(_owner,appkit as uint) !_: return 2}
 trust {loader_start_contender()}
 observed=_probe(appkit)
 trust {loader_finish_contender()}
 assert(th.join()==0)
 assert(observed==!missing)
 assert(_probe(appkit)==!missing)
 assert(trust {loader_valid()}==1)
 0
"""

LOADER = r"""
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int entered, waiting, returned, early, appkit, missing, owner_ok;
static atomic_uint opens, symbols, releases;
static uint64_t object = 32;

void loader_setup(int kind, int fail) { appkit = kind; missing = fail; }
void loader_start_contender(void) {
    pthread_mutex_lock(&gate);
    while (!entered) pthread_cond_wait(&cv, &gate);
    pthread_mutex_unlock(&gate);
}
void loader_finish_contender(void) {
    pthread_mutex_lock(&gate);
    returned = 1;
    pthread_cond_broadcast(&cv);
    pthread_mutex_unlock(&gate);
}
void loader_owner_result(int ok) { owner_ok = ok; }
int loader_valid(void) {
    unsigned nrelease = appkit ? 1 : (missing ? 0 : 3);
    return !early && owner_ok == !missing && opens == (appkit ? 6u : 3u)
           && symbols == (appkit ? 8u : 6u) && releases == nrelease;
}

static void stall_owner(void) {
    pthread_mutex_lock(&gate);
    if (!entered) {
        entered = 1;
        pthread_cond_broadcast(&cv);
        while (!waiting && !returned) pthread_cond_wait(&cv, &gate);
        early = returned;
    }
    pthread_mutex_unlock(&gate);
}

int __real_nanosleep(const struct timespec *rq, struct timespec *rm);
int __wrap_nanosleep(const struct timespec *rq, struct timespec *rm) {
    pthread_mutex_lock(&gate);
    waiting = 1;
    pthread_cond_signal(&cv);
    pthread_mutex_unlock(&gate);
    return __real_nanosleep(rq, rm);
}

void *__wrap_dlopen(const char *path, int mode) {
    assert(mode == 1);
    ++opens;
    if (strstr(path, appkit ? "/AppKit.framework/" : "/libobjc.A.dylib")) stall_owner();
    return &object;
}

static uint64_t pool_push(void) { return 11; }
static void pool_pop(uint64_t pool) { assert(pool == 11); }
static uint64_t device(void) { return 23; }
static uint64_t selector(uint64_t name) {
    return strcmp((const char *)(uintptr_t)name, "release") ? 5 : 17;
}
static uint64_t send0(uint64_t obj, uint64_t sel) {
    assert(obj == 23 && sel == 17);
    ++releases;
    return 0;
}

void *__wrap_dlsym(void *handle, const char *name) {
    assert(handle == &object);
    ++symbols;
    if (!strcmp(name, "objc_msgSend")) return send0;
    if (!strcmp(name, "objc_getClass") || !strcmp(name, "sel_registerName")) return selector;
    if (!strcmp(name, "objc_autoreleasePoolPush")) return pool_push;
    if (!strcmp(name, "objc_autoreleasePoolPop")) return pool_pop;
    if (!strcmp(name, "MTLCreateSystemDefaultDevice")) return missing && !appkit ? 0 : device;
    if (!strcmp(name, "NSDefaultRunLoopMode")) return &object;
    if (!strcmp(name, "NSPasteboardTypeString")) return missing ? 0 : &object;
    assert(0);
    return 0;
}
"""


def run(qq, std, cc, directory):
    source = directory / "loader.qq"
    shim = directory / "loader_shim.c"
    emitted = directory / "loader.c"
    program = directory / "loader"
    source.write_text(PROBE, encoding="ascii")
    shim.write_text(LOADER, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    subprocess.run([qq, "build", "-t", "c11", "--release", "-o", emitted, source],
                   cwd=directory, env=settings, check=True, timeout=60)
    subprocess.run([cc, "-std=gnu11", "-O2", "-pthread", "-Wl,--wrap=dlopen,--wrap=dlsym,--wrap=nanosleep",
                    emitted, shim, "-lm", "-ldl", "-o", program], check=True, timeout=60)
    for kind in ("metal", "appkit"):
        for result in ("ready", "missing"):
            process = subprocess.run([program, kind, result], capture_output=True, timeout=10)
            if process.returncode != 0:
                raise AssertionError((kind, result, process.returncode, process.stderr))
            print(f"{kind} {result} passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.exit(message="Linux linker wrapping is required\n")
    with tempfile.TemporaryDirectory(prefix="qq-darwin-loader-") as temp:
        run(args.qq.resolve(), args.std.resolve(), args.cc, Path(temp).resolve())


if __name__ == "__main__":
    main()
