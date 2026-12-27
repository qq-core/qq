/* Fail the designated local HTTP/2 control write in the response test. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

ssize_t send(int fd, const void *buf, size_t len, int flags) {
    static const unsigned char credit[] = {0, 0, 4, 8, 0, 0, 0, 0, 0, 0, 0, 0, 4};
    static const unsigned char cancel[] = {0, 0, 4, 3, 0, 0, 0, 0, 1, 0, 0, 0, 8};
    const char *fault = getenv("QQ_H2_COMPLETION_FAULT");
    if (fault && ((!strcmp(fault, "credit") && (len == 13 || len == 26) && !memcmp(buf, credit, 13))
                  || (!strcmp(fault, "cancel") && len == 13 && !memcmp(buf, cancel, 13)))) {
        fputs("injected H2 control write failure\n", stderr);
        errno = EPIPE;
        return -1;
    }
    ssize_t (*real_send)(int, const void *, size_t, int) = dlsym(RTLD_NEXT, "send");
    return real_send(fd, buf, len, flags);
}
