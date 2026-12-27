/* Expire the read deadline between decoding a control frame and writing its reply. */
#define _GNU_SOURCE
#include <errno.h>
#include <sys/socket.h>
#include <time.h>

static int armed;
static unsigned reads;
int __real_clock_gettime(clockid_t, struct timespec *);

int __wrap_clock_gettime(clockid_t id, struct timespec *ts) {
    if (id == CLOCK_BOOTTIME) {
        ++armed;
        reads = 0;
        *ts = (struct timespec){0, 1000000};
        return 0;
    }
    if (armed && id == CLOCK_MONOTONIC) {
        *ts = (struct timespec){1000, reads++ ? 5000000 : 0};
        return 0;
    }
    return __real_clock_gettime(id, ts);
}

ssize_t __real_send(int, const void *, size_t, int);

ssize_t __wrap_send(int fd, const void *buf, size_t n, int flags) {
    if (armed == 2) {
        armed = 1;
        errno = EAGAIN;
        return -1;
    }
    return __real_send(fd, buf, n, flags);
}
