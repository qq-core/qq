/* Fail a designated local write or mode restoration in the HTTP/2 test. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

static int restore_fd = -1;
static unsigned ack_count;

ssize_t send(int fd, const void *buf, size_t len, int flags) {
    static const unsigned char credit[] = {0, 0, 4, 8, 0, 0, 0, 0, 0, 0, 0, 0, 4};
    static const unsigned char cancel[] = {0, 0, 4, 3, 0, 0, 0, 0, 1, 0, 0, 0, 8};
    static const unsigned char ack[] = {0, 0, 0, 4, 1, 0, 0, 0, 0};
    static const unsigned char ping[] = {0, 0, 8, 6, 1, 0, 0, 0, 0, 'a', 'f', 't', 'e', 'r', 'e', 'n', 'd'};
    static const unsigned char upload[] = {0, 0, 6, 0, 1, 0, 0, 0, 1, 'u', 'p', 'l', 'o', 'a', 'd'};
    const char *fault = getenv("QQ_H2_COMPLETION_FAULT");
    int is_ack = len == sizeof(ack) && !memcmp(buf, ack, sizeof(ack));
    if (is_ack) ++ack_count;
    if (fault && ((!strcmp(fault, "credit") && (len == 13 || len == 26) && !memcmp(buf, credit, 13))
                  || (!strcmp(fault, "cancel") && len == 13 && !memcmp(buf, cancel, 13))
                  || (!strcmp(fault, "ping") && len == sizeof(ping) && !memcmp(buf, ping, sizeof(ping)))
                  || (!strcmp(fault, "settings") && is_ack && ack_count == 2)
                  || (!strcmp(fault, "upload") && len == sizeof(upload) && !memcmp(buf, upload, sizeof(upload))))) {
        fputs("injected H2 write failure\n", stderr);
        errno = EPIPE;
        return -1;
    }
    if (fault && (!strcmp(fault, "restore") || !strcmp(fault, "restore_limit")) && is_ack) {
        if (ack_count == (!strcmp(fault, "restore_limit") ? 2u : 1u)) restore_fd = fd;
    }
    ssize_t (*real_send)(int, const void *, size_t, int) = dlsym(RTLD_NEXT, "send");
    return real_send(fd, buf, len, flags);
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
    if (fd == restore_fd && command == F_SETFL && !(flags & O_NONBLOCK)) {
        restore_fd = -1;
        fputs("injected H2 mode restoration failure\n", stderr);
        errno = EIO;
        return -1;
    }
    return real_fcntl(fd, command, flags);
}
