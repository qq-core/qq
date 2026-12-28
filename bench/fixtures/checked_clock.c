/* Advance the guest clock independently of the host timeout. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <time.h>
#include <poll.h>
#include <stdlib.h>
#include <unistd.h>

static _Thread_local unsigned step;

int clock_gettime(clockid_t id, struct timespec *ts) {
    if (id == CLOCK_BOOTTIME) {
        *ts = (struct timespec){0, ++step * 1000000L};
        return 0;
    }
    if (getenv("QQ_TEST_NEGATIVE_MONOTONIC")) {
        if (id == CLOCK_MONOTONIC) {
            *ts = (struct timespec){step ? -1 : -2, 0};
            return 0;
        }
        if (id == CLOCK_REALTIME && step == 1) {
            *ts = (struct timespec){-2, 750000000L};
            return 0;
        }
    }
    if (id == CLOCK_MONOTONIC) {
        if (step == 1 || step == 3 || step == 8 || step == 10 || step == 12) {
            errno = EIO;
            return -1;
        }
        if (step == 9) ++step;
        long ns = step == 0 ? 0 : 5000001;
        if ((step >= 5 && step <= 7) || step >= 14) ns += 37000001;
        *ts = (struct timespec){86400, ns};
        return 0;
    }
    int (*read_time)(clockid_t, struct timespec *) = dlsym(RTLD_NEXT, "clock_gettime");
    return read_time(id, ts);
}

int poll(struct pollfd *fds, nfds_t count, int timeout) {
    int (*next)(struct pollfd *, nfds_t, int) = dlsym(RTLD_NEXT, "poll");
    if (step && count == 1 && timeout > 0) {
        if (step == 2 || step == 4 || step == 11 || step == 13) {
            if (timeout != 100) _exit(90);
            ++step;
            errno = EINTR;
            return -1;
        }
        /* After 37.000001 ms, the wait must round up to 63 ms. */
        if ((step != 5 && step != 14) || timeout != 63) _exit(91);
        ++step;
    }
    return next(fds, count, timeout);
}
