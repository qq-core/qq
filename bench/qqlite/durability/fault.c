// Test-only Linux I/O faults for a single C11 driver invocation.
// QQLITE_FAULT selects a syscall, a one-based invocation number and an action.
// QQLITE_FAULT_FILE optionally checks which file received that call.
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static char operation[16], action[16];
static unsigned at;
static atomic_uint calls;

__attribute__((constructor)) static void configure(void) {
    const char *spec = getenv("QQLITE_FAULT");
    if (!spec) return;
    char extra;
    if (sscanf(spec, "%15[a-z]:%u:%15[a-z]%c", operation, &at, action, &extra) != 3 || !at) _exit(87);
}

static int inject(int fd, const char *name) {
    if (strcmp(name, operation) || atomic_fetch_add(&calls, 1) + 1 != at) return 0;
    const char *path = getenv("QQLITE_FAULT_FILE");
    if (path) {
        struct stat target, actual;
        if (stat(path, &target) || fstat(fd, &actual) ||
            target.st_dev != actual.st_dev || target.st_ino != actual.st_ino) _exit(88);
    }
    // The stage name is not known to the test until the process stops.
    if (!strcmp(action, "identify")) {
        struct stat st;
        if (fstat(fd, &st) || dprintf(STDOUT_FILENO, "%ju %ju\n", (uintmax_t)st.st_dev, (uintmax_t)st.st_ino) < 0)
            _exit(87);
        _exit(86);
    }
    if (!strcmp(action, "kill")) _exit(86);
    if (!strcmp(action, "fail")) {
        errno = EIO;
        return -1;
    }
    if (!strcmp(name, "pwrite")) {
        if (!strcmp(action, "short")) return 1;
        if (!strcmp(action, "tear")) return 2;
    }
    _exit(87);
}

ssize_t pwrite(int fd, const void *buf, size_t n, off_t offset) {
    int op = inject(fd, "pwrite");
    if (op < 0) return -1;
    ssize_t result = syscall(SYS_pwrite64, fd, buf, op ? n / 2 : n, offset);
    if (op == 2) _exit(result > 0 && (size_t)result < n ? 86 : 87);
    return result;
}

int fsync(int fd) {
    return inject(fd, "fsync") < 0 ? -1 : (int)syscall(SYS_fsync, fd);
}

int ftruncate(int fd, off_t size) {
    return inject(fd, "ftruncate") < 0 ? -1 : (int)syscall(SYS_ftruncate, fd, size);
}
