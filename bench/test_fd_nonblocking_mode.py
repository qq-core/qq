#!/usr/bin/env python3
"""Check that Linux C11 changes nonblocking mode without overwriting other flags."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROBE = """main() int uses net:
 trust {fd_set_nonblock(1,true)}
"""

WRAPPERS = r"""
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <sys/ioctl.h>

static int watched, alias_fd, append_mode, updates;

int __real_fcntl(int fd, int command, ...);
int __real_ioctl(int fd, unsigned long request, ...);

void probe_arm(int fd, int duplicate, int mode) {
    watched = fd;
    alias_fd = duplicate;
    append_mode = mode;
    updates = 0;
}

int probe_updates(void) { return updates; }

static void update_append(void) {
    int flags = __real_fcntl(alias_fd, F_GETFL);
    if (flags < 0 || __real_fcntl(alias_fd, F_SETFL, (flags & ~O_APPEND) | append_mode) < 0) exit(2);
    ++updates;
}

int __wrap_fcntl(int fd, int command, ...) {
    if (command == F_GETFL) {
        int snapshot = __real_fcntl(fd, command);
        if (fd == watched) update_append();
        return snapshot;
    }
    if (command != F_SETFL) exit(3);
    va_list args;
    va_start(args, command);
    int flags = va_arg(args, int);
    va_end(args);
    return __real_fcntl(fd, command, flags);
}

int __wrap_ioctl(int fd, unsigned long request, ...) {
    if (request != FIONBIO || fd != watched) exit(3);
    va_list args;
    va_start(args, request);
    int *enabled = va_arg(args, int *);
    va_end(args);
    update_append();
    return __real_ioctl(fd, request, enabled);
}

"""

CONTROL = r"""
#define main unused_qq_main
#include "probe.c"
#undef main
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>

int __real_fcntl(int fd, int command, ...);
void probe_arm(int fd, int duplicate, int mode);
int probe_updates(void);

int main(void) {
    FILE *file = tmpfile();
    if (!file) return 2;
    int watched = fileno(file);
    int alias_fd = dup(watched);
    if (alias_fd < 0) return 2;
    int discarded = 0;
    for (int enabled = 0; enabled <= 1; ++enabled) {
        int append_mode = enabled ? O_APPEND : 0;
        if (__real_fcntl(alias_fd, F_SETFL, enabled ? 0 : O_APPEND | O_NONBLOCK) < 0) return 2;
        probe_arm(watched, alias_fd, append_mode);
        if (qq_set_nb(watched, enabled) || probe_updates() != 1) return 3;
        int flags = __real_fcntl(alias_fd, F_GETFL);
        if (flags < 0 || !!(flags & O_NONBLOCK) != enabled) return 3;
        if ((flags & O_APPEND) != append_mode) {
            fprintf(stderr, "nonblocking update discarded O_APPEND when setting mode to %d\n", enabled);
            discarded = 1;
        }
    }
    close(alias_fd);
    if (fclose(file)) return 2;
    return discarded ? 4 : 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        print("SKIP Linux file status flag test")
        return
    compiler = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-fd-mode-") as temp:
        case = Path(temp)
        (case / "probe.qq").write_text(PROBE, encoding="ascii")
        (case / "control.c").write_text(CONTROL, encoding="ascii")
        # Keep linker interposition and its counter outside the optimizer's translation unit.
        (case / "wrappers.c").write_text(WRAPPERS, encoding="ascii")
        settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
        subprocess.run([compiler, "build", "-t", "c11", "--release", "-o", "probe.c", "probe.qq"],
                       cwd=case, env=settings, check=True, timeout=60)
        subprocess.run([args.cc, "-std=gnu11", "-O2", "-Wl,--wrap=fcntl,--wrap=ioctl",
                        "control.c", "wrappers.c", "-lm", "-o", "control"], cwd=case, check=True, timeout=60)
        result = subprocess.run([case / "control"], cwd=case, check=False, timeout=5)
        if result.returncode:
            raise SystemExit(f"Nonblocking flag probe exited {result.returncode}")
    print("Nonblocking mode preserved the append flag through both transitions")


if __name__ == "__main__":
    main()
