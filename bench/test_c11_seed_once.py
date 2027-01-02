#!/usr/bin/env python3
"""Check that interrupted first use leaves one usable initializer across C11 units."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

CI_SUITE = "pair"

ROOT = Path(__file__).resolve().parents[1]
PRIMARY = """\
#define QQ_SHARED
#define main primary_main
#define getentropy test_fill
#include "app.c"
#undef main
#include <pthread.h>

static unsigned calls;
extern uint64_t other(void);

int test_fill(void *p, size_t n) {
    if (++calls == 1) {
        if (pthread_cancel(pthread_self())) abort();
        pthread_testcancel();
        abort();
    }
    memset(p, 1, n);
    return 0;
}

static void *start(void *arg) {
    (void)arg;
    (void)qq_hash_seed();
    return NULL;
}

int main(void) {
    pthread_t worker;
    void *result;
    if (pthread_create(&worker, NULL, start, NULL)) return 1;
    if (pthread_join(worker, &result) || result != PTHREAD_CANCELED) return 2;
    uint64_t a = other();
    uint64_t b = qq_hash_seed();
    if (calls != 2 || !a || !b || a == b) return 3;
    return 0;
}
"""
SECONDARY = """\
#define QQ_SHARED extern
#define QQ_SECONDARY
#define main secondary_main
#define getentropy test_fill
#include "app.c"
uint64_t other(void) { return qq_hash_seed(); }
"""


def suite(driver, root, cc):
    source = root / "app.qq"
    source.write_text("main() uint: sys_hash_seed()\n", encoding="ascii")
    app = root / "app.c"
    subprocess.run(
        [driver, "build", "-t", "c11", "-o", app, source], check=True, cwd=root,
        env={**os.environ, "QQ_STD": str(ROOT / "std")}, timeout=30,
    )
    (root / "primary.c").write_text(PRIMARY, encoding="ascii")
    (root / "secondary.c").write_text(SECONDARY, encoding="ascii")
    binary = root / "test"
    subprocess.run(
        [cc, "-std=c11", "-Werror=implicit-function-declaration", "-O2", "-pthread",
         "primary.c", "secondary.c", "-o", binary], check=True, cwd=root, timeout=30,
    )
    subprocess.run([binary], check=True, cwd=root, timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    for label, driver in (("Stage 0", args.stage0), ("Selfhost", args.selfhost)):
        with tempfile.TemporaryDirectory(prefix="qq_seed_once_") as temp:
            suite(driver.resolve(), Path(temp), args.cc)
            print(f"PASS {label} interrupted initialization and split C11 units")


if __name__ == "__main__":
    main()
