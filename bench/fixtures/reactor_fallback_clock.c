/* End a fallback poll window before the public wait deadline. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

static _Thread_local unsigned elapsed_ms, waits;

int clock_gettime(clockid_t id, struct timespec *out) {
    if (id == CLOCK_MONOTONIC) {
        out->tv_sec = 1000 + elapsed_ms / 1000;
        out->tv_nsec = (elapsed_ms % 1000) * 1000000L;
        return 0;
    }
    int (*real_clock)(clockid_t, struct timespec *) = dlsym(RTLD_NEXT, "clock_gettime");
    return real_clock(id, out);
}

int poll(struct pollfd *fds, nfds_t count, int ms) {
    int (*real_poll)(struct pollfd *, nfds_t, int) = dlsym(RTLD_NEXT, "poll");
    const char *mode = getenv("QQ_REACTOR_FALLBACK_CASE");
    if (mode && !strcmp(mode, "mixed") && !ms && waits < 2) {
        static _Thread_local struct rlimit saved;
        if (!waits++) {
            if (getrlimit(RLIMIT_NOFILE, &saved) || saved.rlim_cur < 65) _Exit(91);
            struct rlimit low = {64, saved.rlim_max};
            if (setrlimit(RLIMIT_NOFILE, &low)) _Exit(92);
        }
        int result = real_poll(fds, count, ms);
        if (count == 65) {
            int saved_errno = errno;
            if (result >= 0 || saved_errno != EINVAL || setrlimit(RLIMIT_NOFILE, &saved)) _Exit(93);
            waits = 2;
            fprintf(stderr, "reactor fallback poll 0\n");
            errno = saved_errno;
        }
        return result;
    }
    if (!mode || !ms || count != 3 || fds[0].events != 0 ||
        fds[1].events != POLLIN || fds[2].events != POLLIN) {
        return real_poll(fds, count, ms);
    }
    fprintf(stderr, "reactor fallback poll %d\n", ms);
    if (++waits > 2) _Exit(90);
    if (waits == 1 || !strcmp(mode, "expired")) {
        for (nfds_t i = 0; i < count; i++) fds[i].revents = 0;
        elapsed_ms += waits == 1 ? 10000 : (unsigned)ms;
        return 0;
    }
    return real_poll(fds, count, 0);
}
