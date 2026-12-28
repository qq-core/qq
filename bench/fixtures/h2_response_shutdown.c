/* Shorten or fail a local write, or fail mode restoration in the HTTP/2 test. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>

#ifdef __GLIBC__
typedef unsigned long ioctl_request;
#else
typedef int ioctl_request;
#endif

static int restore_fd = -1;
static int stalled_fd = -1;
static unsigned ack_count;

ssize_t send(int fd, const void *buf, size_t len, int flags) {
    static const unsigned char credit[] = {0, 0, 4, 8, 0, 0, 0, 0, 0, 0, 0, 0, 4};
    static const unsigned char cancel[] = {0, 0, 4, 3, 0, 0, 0, 0, 1, 0, 0, 0, 8};
    static const unsigned char ack[] = {0, 0, 0, 4, 1, 0, 0, 0, 0};
    static const unsigned char ping[] = {0, 0, 8, 6, 1, 0, 0, 0, 0, 'a', 'f', 't', 'e', 'r', 'e', 'n', 'd'};
    static const unsigned char upload[] = {0, 0, 6, 0, 1, 0, 0, 0, 1, 'u', 'p', 'l', 'o', 'a', 'd'};
    const char *fault = getenv("QQ_H2_COMPLETION_FAULT");
    if (fd == stalled_fd) {
        stalled_fd = -1;
        fputs("injected H2 would-block after short credit\n", stderr);
        errno = EAGAIN;
        return -1;
    }
    int is_ack = len == sizeof(ack) && !memcmp(buf, ack, sizeof(ack));
    int is_upload = len == sizeof(upload) && !memcmp(buf, upload, sizeof(upload));
    int is_credit = (len == 13 || len == 26) && !memcmp(buf, credit, sizeof(credit));
    if (is_ack) ++ack_count;
    if (fault && ((!strcmp(fault, "credit") && is_credit)
                  || (!strcmp(fault, "cancel") && len == 13 && !memcmp(buf, cancel, 13))
                  || (!strcmp(fault, "ping") && len == sizeof(ping) && !memcmp(buf, ping, sizeof(ping)))
                  || (!strcmp(fault, "settings") && is_ack && ack_count == 2)
                  || (!strcmp(fault, "upload") && is_upload))) {
        fputs("injected H2 write failure\n", stderr);
        errno = EPIPE;
        return -1;
    }
    if (fault && (!strcmp(fault, "restore") || !strcmp(fault, "restore_limit")) && is_ack) {
        if (ack_count == (!strcmp(fault, "restore_limit") ? 2u : 1u)) restore_fd = fd;
    }
    int stall = fault && !strcmp(fault, "stalled_credit");
    int boundary = fault && len == 26 && !strcmp(fault, "credit_boundary");
    int stream_started = fault && len == 26 && !strcmp(fault, "stream_credit_started");
    if (fault && ((!strcmp(fault, "short_upload") && is_upload)
                  || ((!strcmp(fault, "short_credit") || stall || boundary || stream_started) && is_credit))) {
        fputs("injected short H2 write\n", stderr);
        /* Stop before, at, or just beyond the end of the connection frame. */
        len = stream_started ? sizeof(credit) + 1 : boundary ? sizeof(credit) : 10;
        if (stall) stalled_fd = fd;
    }
    ssize_t (*real_send)(int, const void *, size_t, int) = dlsym(RTLD_NEXT, "send");
    return real_send(fd, buf, len, flags);
}

static int fail_restore(int fd) {
    if (restore_fd < 0 || fd != restore_fd) return 0;
    restore_fd = -1;
    fputs("injected H2 mode restoration failure\n", stderr);
    errno = EIO;
    return 1;
}

int fcntl(int fd, int command, ...) {
    int (*real_fcntl)(int, int, ...) = dlsym(RTLD_NEXT, "fcntl");
    if (command == F_GETFL || command == F_GETFD) return real_fcntl(fd, command);
    if (command != F_SETFL && command != F_SETFD) {
        fputs("unexpected fcntl operation in HTTP/2 fixture\n", stderr);
        errno = EINVAL;
        return -1;
    }
    va_list ap;
    va_start(ap, command);
    int flags = va_arg(ap, int);
    va_end(ap);
    if (command == F_SETFL && !(flags & O_NONBLOCK) && fail_restore(fd)) return -1;
    return real_fcntl(fd, command, flags);
}

int ioctl(int fd, ioctl_request request, ...) {
    if (request != FIONBIO) {
        fputs("unexpected ioctl operation in HTTP/2 fixture\n", stderr);
        errno = EINVAL;
        return -1;
    }
    va_list ap;
    va_start(ap, request);
    int *enabled = va_arg(ap, int *);
    va_end(ap);
    if (!*enabled && fail_restore(fd)) return -1;
    int (*real_ioctl)(int, ioctl_request, ...) = dlsym(RTLD_NEXT, "ioctl");
    return real_ioctl(fd, request, enabled);
}
