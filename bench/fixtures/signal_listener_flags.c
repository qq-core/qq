#define poll qq_test_poll
#define main qq_fixture_main
#include "signal_accepted_mode.c"
#undef main
#undef poll

extern int poll(struct pollfd *, nfds_t, int);

static int alias_fd, append_after, updates;

int qq_test_poll(struct pollfd *fds, nfds_t count, int timeout) {
    int flags = fcntl(alias_fd, F_GETFL);
    if (count != 1 || timeout != -1 || flags < 0 || !(flags & O_NONBLOCK) ||
        fcntl(alias_fd, F_SETFL, (flags & ~O_APPEND) | append_after) < 0) {
        errno = EINVAL;
        return -1;
    }
    ++updates;
    if (!append_after) {
        errno = EIO;
        return -1;
    }
    fds[0].revents = POLLIN;
    return 1;
}

int main(void) {
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    if (listener < 0) return 2;
    struct sockaddr_in address = {0};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t length = sizeof(address);
    if (bind(listener, (struct sockaddr *)&address, length) < 0 ||
        listen(listener, 1) < 0 ||
        getsockname(listener, (struct sockaddr *)&address, &length) < 0) return 2;
    alias_fd = dup(listener);
    int client = socket(AF_INET, SOCK_STREAM, 0);
    if (alias_fd < 0 || client < 0 ||
        connect(client, (struct sockaddr *)&address, length) < 0) return 2;

    // Make readiness real before the hook provides a deterministic alias update.
    struct pollfd ready = {listener, POLLIN, 0};
    if (poll(&ready, 1, 5000) != 1 || !(ready.revents & POLLIN)) return 2;

    int discarded = 0;
    for (int round = 0; round < 2; ++round) {
        // Complete an alias update during the wait before returning readiness or an error.
        append_after = round == 0 ? O_APPEND : 0;
        int flags = fcntl(alias_fd, F_GETFL);
        if (flags < 0 || fcntl(alias_fd, F_SETFL, (flags & ~O_APPEND) |
                              (round == 0 ? 0 : O_APPEND)) < 0) return 2;
        int accepted = (int)qq_tcp_accept((uint64_t)listener);
        if (updates != round + 1 || (accepted >= 0) != (round == 0)) return 3;
        if (accepted >= 0) {
            int mode = fcntl(accepted, F_GETFL);
            int descriptor = fcntl(accepted, F_GETFD);
            close(accepted);
            if (mode < 0 || (mode & O_NONBLOCK) || descriptor < 0 ||
                !(descriptor & FD_CLOEXEC)) return 4;
        }
        flags = fcntl(alias_fd, F_GETFL);
        if (flags < 0 || (flags & O_NONBLOCK)) return 5;
        if ((flags & O_APPEND) != append_after) {
            fprintf(stderr, "accept discarded the listener alias append update in round %d\n", round);
            discarded = 1;
        }
    }
    close(client);
    close(alias_fd);
    close(listener);
    return discarded ? 1 : 0;
}
