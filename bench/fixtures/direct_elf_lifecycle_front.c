#include <stdint.h>
#include <stdlib.h>
#include <unistd.h>

#define MARK(s) do { \
    if (write(STDOUT_FILENO, s "\n", sizeof(s)) != (ssize_t)sizeof(s)) _exit(80); \
} while (0)

extern int qq_test_lifecycle_state(int);
static int32_t (*shutdown_callback)(int32_t);

__attribute__((constructor)) static void start(void) {
    if (qq_test_lifecycle_state(31) == 19) {
        MARK("front-init");
    } else {
        MARK("missing-state-init");
    }
}

static void on_exit_callback(void) {
    MARK("c-atexit");
}

int32_t qq_test_lifecycle(int32_t (*callback)(int32_t)) {
    if (atexit(on_exit_callback) != 0 || qq_test_lifecycle_state(41) != 31) {
        return 0;
    }
    shutdown_callback = callback;
    return 41;
}

__attribute__((destructor)) static void finish(void) {
    MARK("front-fini");
    if (!shutdown_callback || shutdown_callback(41) != 73) {
        MARK("unexpected-callback");
    }
}
