/* Model capped polls and early empty results with a scripted clock. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>

static _Thread_local unsigned elapsed_ms, waits;
static _Thread_local int upload_fd = -1, stalled_fd = -1;

/* Both write and send can carry the first socket write. */
static int stall_once(int fd) {
    if (fd < 0 || fd != stalled_fd) return 0;
    stalled_fd = -1;
    errno = EAGAIN;
    return 1;
}

ssize_t write(int fd, const void *data, size_t len) {
    if (stall_once(fd)) return -1;
    ssize_t (*real_write)(int, const void *, size_t) = dlsym(RTLD_NEXT, "write");
    return real_write(fd, data, len);
}

ssize_t send(int fd, const void *data, size_t len, int flags) {
    if (stall_once(fd)) return -1;
    static const unsigned char upload[] = {0, 0, 6, 0, 1, 0, 0, 0, 1, 'u', 'p', 'l', 'o', 'a', 'd'};
    const char *mode = getenv("QQ_TCP_WINDOW_CASE");
    if (mode && !strncmp(mode, "upload-", 7) && upload_fd < 0
        && len == sizeof(upload) && !memcmp(data, upload, len)) {
        upload_fd = fd;
        errno = EAGAIN;
        return -1;
    }
    ssize_t (*real_send)(int, const void *, size_t, int) = dlsym(RTLD_NEXT, "send");
    return real_send(fd, data, len, flags);
}

int clock_gettime(clockid_t id, struct timespec *ts) {
    if (id == CLOCK_MONOTONIC) {
        ts->tv_sec = 1000 + elapsed_ms / 1000;
        ts->tv_nsec = (elapsed_ms % 1000) * 1000000L;
        return 0;
    }
    int (*real_clock)(clockid_t, struct timespec *) = dlsym(RTLD_NEXT, "clock_gettime");
    return real_clock(id, ts);
}

int poll(struct pollfd *fds, nfds_t count, int timeout) {
    int (*real_poll)(struct pollfd *, nfds_t, int) = dlsym(RTLD_NEXT, "poll");
    const char *mode = getenv("QQ_TCP_WINDOW_CASE");
    if (mode && !strcmp(mode, "write-retry") && count == 1 && fds[0].fd < 0 && timeout == 1) {
        elapsed_ms++;
        return 0;
    }
    if (!mode || count != 1 || timeout <= 0 || fds[0].fd < 0) {
        return real_poll(fds, count, timeout);
    }
    int events = !strncmp(mode, "read-", 5) || !strncmp(mode, "idle-", 5) ? POLLIN : POLLOUT;
    if (!strncmp(mode, "upload-", 7)) {
        if (fds[0].fd != upload_fd) return real_poll(fds, count, timeout);
        events = POLLIN | POLLOUT;
    }
    if (fds[0].events != events) return real_poll(fds, count, timeout);
    fprintf(stderr, "tcp deadline poll %d\n", timeout);
    fds[0].revents = 0;
    waits++;
    if (!strcmp(mode, "idle-late")) {
        elapsed_ms += (unsigned)timeout;
        return real_poll(fds, count, 100);
    }
    if (strstr(mode, "-early")) {
        /* One empty poll leaves the clock on its previous tick. */
        if (waits == 1) return 0;
        if (waits == 2) { elapsed_ms += 2; return 0; }
        if (waits != 3) _Exit(90);
    } else {
        if (waits == 1) { elapsed_ms += 10000; return 0; }
        if (!strcmp(mode, "write-retry")) {
            if (waits == 2) stalled_fd = fds[0].fd;
            else if (waits != 3) _Exit(90);
            fds[0].revents = waits == 2 ? POLLHUP : POLLHUP | POLLOUT;
            return 1;
        }
        if (waits != 2) _Exit(90);
    }
    if (strstr(mode, "-expiry")) {
        elapsed_ms += (unsigned)timeout;
        return 0;
    }
    if (strstr(mode, "-late")) elapsed_ms += (unsigned)timeout;
    if (!strcmp(mode, "write-peer-eof")) fds[0].revents = POLLOUT | POLLHUP;
    else if (!strcmp(mode, "write-error")) fds[0].revents = POLLOUT | POLLERR;
    else return real_poll(fds, count, 100);
    return 1;
}
