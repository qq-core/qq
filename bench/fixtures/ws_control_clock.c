/* Expire the read deadline between decoding a control frame and writing its reply. */
#define _GNU_SOURCE
#include <errno.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <time.h>

static int armed;
static unsigned reads;
static int short_sent;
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

/* The runtime uses write for a new file descriptor and can cache the send path. */
static int limit_write(size_t *n, int via_send) {
    if (armed != 2 || !*n) return 0;
    const char *partial = getenv("QQ_WS_PARTIAL_PONG");
    if (partial && partial[0] == '1') {
        if (!short_sent && *n > 1) {
            short_sent = 1;
            *n = 1;
            return 0;
        }
    } else if (!via_send) {
        return 0;
    }
    armed = 1;
    errno = EAGAIN;
    return -1;
}

ssize_t __real_write(int, const void *, size_t);
ssize_t __wrap_write(int fd, const void *buf, size_t n) {
    if (limit_write(&n, 0) < 0) return -1;
    return __real_write(fd, buf, n);
}

ssize_t __real_send(int, const void *, size_t, int);
ssize_t __wrap_send(int fd, const void *buf, size_t n, int flags) {
    if (limit_write(&n, 1) < 0) return -1;
    return __real_send(fd, buf, n, flags);
}
