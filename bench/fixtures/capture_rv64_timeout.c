// SPDX-License-Identifier: Apache-2.0
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int write_all(int fd, const void *buf, size_t n) {
    const char *p = buf;
    while (n) {
        ssize_t got = write(fd, p, n);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) return 1;
        p += got;
        n -= (size_t)got;
    }
    return 0;
}

static int mark(const char *file, const char *kind) {
    int fd = open(file, O_WRONLY | O_APPEND | O_CREAT, 0600);
    if (fd < 0) return 1;
    char line[64];
    int n = snprintf(line, sizeof line, "%s %ld\n", kind, (long)getpid());
    int rc = write_all(fd, line, (size_t)n);
    return close(fd) || rc;
}

static int hold(void) {
    struct timespec delay = {5, 0};
    while (nanosleep(&delay, &delay) && errno == EINTR) {}
    return 99;
}

int main(int argc, char **argv) {
    if (argc != 3 || mark(argv[2], "leader")) return 93;
    const char *mode = argv[1];
    if (!strcmp(mode, "small")) {
        const char out[] = {'o', 0, 'u', 't', (char)0xff};
        return write_all(1, out, sizeof out) || write_all(2, "err", 3) ? 92 : 127;
    }
    if (!strcmp(mode, "signal")) {
        raise(SIGTERM);
        return 90;
    }
    if (!strcmp(mode, "closed")) {
        close(1);
        close(2);
        return hold();
    }
    if (!strcmp(mode, "descendant")) {
        pid_t pid = fork();
        if (pid < 0) return 91;
        if (pid) return 17;
        if (mark(argv[2], "descendant")) return 93;
        return hold();
    }
    unsigned char out[4096], err[4096];
    for (size_t i = 0; i < sizeof out; i++) {
        out[i] = (unsigned char)i;
        err[i] = (unsigned char)~i;
    }
    if (!strcmp(mode, "flood")) {
        for (;;) if (write_all(1, out, sizeof out) || write_all(2, err, sizeof err)) return 92;
    }
    if (!strcmp(mode, "limit")) {
        if (write_all(1, out, sizeof out)) return 92;
        return hold();
    }
    if (strcmp(mode, "dual")) return 90;
    for (unsigned i = 0; i < 16; i++) {
        if (write_all(1, out, sizeof out) || write_all(2, err, sizeof err)) return 92;
    }
    return 23;
}
