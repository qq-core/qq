/* Model capped polls and early empty results with a scripted clock. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static _Thread_local unsigned elapsed_ms, waits;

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
    if (!mode || count != 1 || timeout <= 0 || fds[0].fd < 0) {
        return real_poll(fds, count, timeout);
    }
    int events = !strncmp(mode, "read-", 5) ? POLLIN : POLLOUT;
    if (fds[0].events != events) return real_poll(fds, count, timeout);
    fprintf(stderr, "tcp deadline poll %d\n", timeout);
    fds[0].revents = 0;
    waits++;
    if (strstr(mode, "-early")) {
        /* One empty poll leaves the clock on its previous tick. */
        if (waits == 1) return 0;
        if (waits == 2) { elapsed_ms += 2; return 0; }
        if (waits != 3) _Exit(90);
    } else {
        if (waits == 1) { elapsed_ms += 10000; return 0; }
        if (waits != 2) _Exit(90);
    }
    if (strstr(mode, "-expiry")) {
        elapsed_ms += (unsigned)timeout;
        return 0;
    }
    if (strstr(mode, "-late")) elapsed_ms += (unsigned)timeout;
    return real_poll(fds, count, 100);
}
