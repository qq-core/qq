#include <errno.h>
#include <stdint.h>
#include <sys/types.h>
#include <unistd.h>

struct socket_fdinfo {
    struct { uint64_t soi_so; } psi;
};

enum { PROC_PIDFDSOCKETINFO = 3 };
static int calls;

static int proc_pidfdinfo(int pid, int fd, int flavor, void *buf, int size) {
    struct socket_fdinfo *info = buf;
    ++calls;
    if (pid <= 0 || flavor != PROC_PIDFDSOCKETINFO || size != (int)sizeof(*info)) return 0;
    if (calls > 2) {
        errno = EIO;
        return -1;
    }
    if (fd && calls == 1) {
        errno = EINTR;
        return fd == 1 ? 0 : -1;
    }
    if (fd < 2) return 0;
    info->psi.soi_so = fd == 3 ? 0 : 42;
    return fd == 4 ? size - 1 : size;
}

#ifndef __APPLE__
#define __APPLE__ 1
#endif
#include "signal_accept_identity.h"

int main(void) {
    uint64_t a, b;
    errno = EINTR;
    if (qq_signal_accept_identity(0, &a, &b) || calls != 1) return 1;
    calls = 0;
    if (qq_signal_accept_identity(1, &a, &b) || calls != 2) return 2;
    calls = 0;
    if (!qq_signal_accept_identity(2, &a, &b) || calls != 2 || a != 42 || b != 0) return 3;
    calls = 0;
    if (qq_signal_accept_identity(3, &a, &b) || calls != 2) return 4;
    calls = 0;
    if (qq_signal_accept_identity(4, &a, &b) || calls != 2) return 5;
    return 0;
}
