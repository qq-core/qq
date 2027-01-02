#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <time.h>

static int clocks, waits, elapsed_ms;

static int mode(const char *name) {
    const char *requested = getenv("QQ_REACTOR_CASE");
    return requested && !strcmp(requested, name);
}

static int bad_time(void) {
    return mode("bad-nanos") || mode("negative-seconds") || mode("overflow");
}

int __wrap_clock_gettime(clockid_t id, struct timespec *out) {
    assert(id == CLOCK_MONOTONIC && out);
    ++clocks;
    // Fault the shared timer budget after creating the context, entering
    // the turn and arming the task. Queued I/O must check its first sample.
    if ((clocks == 1 && (mode("initial") || mode("wake-clock") || mode("read-clock"))) ||
        (clocks == 2 && (mode("retry") || mode("stale"))) ||
        (clocks == 4 && mode("timer-clock"))) {
        *out = (struct timespec){444, 321};
        errno = mode("initial") ? EPERM : EINVAL;
        return -1;
    }
    // Each sample before the wait costs two milliseconds. A stale task timeout
    // can carry the next turn past the context deadline.
    // While rechecking the poll timeout after the first slice, each sample
    // costs one millisecond.
    if (mode("task-timer") || mode("poll-timeout")) {
        if (mode("task-timer") && !waits) elapsed_ms += 2;
        if (mode("poll-timeout") && waits == 1) ++elapsed_ms;
        *out = (struct timespec){42, elapsed_ms * 1000000};
    } else if (mode("zero-deadline")) *out = (struct timespec){42, waits * 1000000};
    else if (mode("slice-backwards")) *out = (struct timespec){42, !waits ? 0 : waits == 1 ? 10000000 : 5000000};
    else if (mode("zero")) *out = (struct timespec){0, (clocks - 1) * 1000000};
    else if (mode("backwards") && clocks == 2) *out = (struct timespec){41, 0};
    else if (mode("expired"))
        *out = clocks == 1 ? (struct timespec){42, 999100000} : (struct timespec){43, 59100000};
    else if (mode("bad-nanos")) *out = (struct timespec){42, 1000000000};
    else if (mode("negative-seconds")) *out = (struct timespec){-1, 0};
    else if (mode("max-ns") || mode("overflow"))
        *out = (struct timespec){18446744073LL, 709551615 + mode("overflow")};
    else *out = (struct timespec){42, 0};
    return 0;
}

int __real_epoll_wait(int fd, struct epoll_event *es, int count, int ms);

int __wrap_epoll_wait(int fd, struct epoll_event *es, int count, int ms) {
    assert(fd >= 0 && es && count == 64);
    ++waits;
    if (mode("task-timer") || mode("poll-timeout")) {
        assert(ms > 0 && ms <= (mode("task-timer") ? 15 : 10));
        elapsed_ms += ms;
        return 0;
    }
    if (mode("slice-backwards")) {
        assert(waits <= 2 && ms == 10);
        return 0;
    }
    if (mode("zero-wake") || mode("zero-deadline") || mode("wake-clock")) {
        assert(ms == 0);
        if (mode("zero-wake") && waits == 1) { errno = EINTR; return -1; }
        return __real_epoll_wait(fd, es, count, ms);
    }
    assert(ms == ((mode("zero") && waits == 2) ? 59 : 60));
    if (waits == 1 && (mode("retry") || mode("zero") || mode("backwards") || mode("expired"))) {
        errno = EINTR;
        return -1;
    }
    if (mode("stale") && waits == 1) {
        es[0].events = EPOLLIN;
        es[0].data.u64 = 16;
        return 1;
    }
    return 0;
}

__attribute__((destructor))
static void check_calls(void) {
    if (mode("task-timer") || mode("poll-timeout")) {
        assert(waits == (mode("task-timer") ? 1 : 2));
        if (mode("poll-timeout")) assert(elapsed_ms >= 18);
        return;
    }
    if (mode("read-clock") || mode("timer-clock") || bad_time()) {
        assert(clocks == (mode("timer-clock") ? 4 : 1) && !waits);
        return;
    }
    if (mode("zero-deadline") || mode("wake-clock") || mode("slice-backwards")) {
        assert(waits == (mode("slice-backwards") ? 2 : 1));
        return;
    }
    if (mode("zero-wake")) {
        assert(clocks == 0 && waits == 3);
        return;
    }
    assert(clocks == (mode("plain") || mode("max-ns") || mode("initial") ? 1 : 2));
    assert(waits == (mode("initial") ? 0 : mode("zero") ? 2 : 1));
}
