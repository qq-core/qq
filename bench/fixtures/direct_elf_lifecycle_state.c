#include <unistd.h>

#define MARK(s) do { \
    if (write(STDOUT_FILENO, s "\n", sizeof(s)) != (ssize_t)sizeof(s)) _exit(80); \
} while (0)

static _Thread_local int current = 7;

int qq_test_lifecycle_state(int next) {
    int previous = current;
    current = next;
    return previous;
}

__attribute__((constructor)) static void start(void) {
    if (qq_test_lifecycle_state(19) == 7) {
        MARK("state-init");
    } else {
        MARK("unexpected-initial-tls");
    }
}

__attribute__((destructor)) static void finish(void) {
    if (current == 41) {
        MARK("state-fini");
    } else {
        MARK("unexpected-final-tls");
    }
}
