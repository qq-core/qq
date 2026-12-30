// A new process keeps the Python driver's resident heap out of child ru_maxrss.
#define _GNU_SOURCE
#include <signal.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "../sibling_counters.h"

static uint64_t now(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) _exit(125);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc < 2) return 125;
    char **args = argv + 1;
    struct sibling *siblings = NULL;
    size_t count = 0;
    if (!strcmp(*args, "--siblings")) {
        args++;
        siblings = sibling_args(&args, &count);
        if (!siblings) return 125;
    }
    uint64_t before[2], after[2];
    int observed = count && capture(siblings, count, 0, before, now);
    uint64_t start = now();
    pid_t child = fork();
    if (child < 0) return 125;
    if (!child) {
        alarm(120);
        execv(args[0], args);
        _exit(126);
    }
    int status;
    struct rusage usage;
    while (wait4(child, &status, 0, &usage) != child) {
        if (errno != EINTR) return 125;
    }
    uint64_t end = now();
    observed = observed && capture(siblings, count, 1, after, now);
    if (!WIFEXITED(status) || WEXITSTATUS(status)) return 1;
    fprintf(stderr, "%" PRIu64 " %ld %ld %ld\n", end - start, usage.ru_maxrss, usage.ru_nivcsw, usage.ru_inblock);
    write_counters(stderr, observed, siblings, count, before, start, end, after);
    free(siblings);
    return 0;
}
