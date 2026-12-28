#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>

static void fail(void) {
    static const char mark[] = "INTERPOSE FAILED\n";
    (void)write(STDERR_FILENO, mark, sizeof(mark) - 1);
    _exit(90);
}

static int update_alias(int fd, struct sockaddr *address, socklen_t *length) {
    static int updated;
    if (fd != STDIN_FILENO || updated) return accept(fd, address, length);
    updated = 1;

    int alias = dup(fd);
    if (alias < 0) fail();
    int flags = fcntl(alias, F_GETFL);
    if (flags < 0 || !(flags & O_NONBLOCK)) fail();
    int wanted = flags ^ O_APPEND;
    if (fcntl(alias, F_SETFL, wanted) < 0 || fcntl(alias, F_GETFL) != wanted || close(alias) < 0) fail();

    static const char mark[] = "INTERPOSE UPDATED\n";
    if (write(STDERR_FILENO, mark, sizeof(mark) - 1) != sizeof(mark) - 1) fail();
    if (getenv("QQ_TEST_ACCEPT_ERROR")) {
        errno = EIO;
        return -1;
    }
    return accept(fd, address, length);
}

__attribute__((used, section("__DATA,__interpose,interposing")))
static const struct {
    int (*replacement)(int, struct sockaddr *, socklen_t *);
    int (*original)(int, struct sockaddr *, socklen_t *);
} interpose = {update_alias, accept};
