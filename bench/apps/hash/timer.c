#define _GNU_SOURCE
#include <signal.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "../sibling_counters.h"

static long long monotonic_ns(void) {
    struct timespec value;
    if (clock_gettime(CLOCK_MONOTONIC, &value) != 0) return -1;
    return (long long)value.tv_sec * 1000000000LL + value.tv_nsec;
}

static uint64_t snapshot_ns(void) {
    long long time = monotonic_ns();
    if (time < 0) _exit(3);
    return (uint64_t)time;
}

static int measure(char **args, struct sibling *siblings, size_t count) {
    uint64_t before[2], after[2];
    int observed = count && capture(siblings, count, 0, before, snapshot_ns);
    pid_t owner = getpid();
    long long start = monotonic_ns();
    if (start < 0) return 3;
    pid_t child = fork();
    if (child < 0) return 4;
    if (child == 0) {
        // Linux hash workloads use threads. Stop the worker process if the timer is killed.
        // Recheck the parent in case the timer died before prctl.
        if (prctl(PR_SET_PDEATHSIG, (unsigned long)SIGKILL, 0UL, 0UL, 0UL) || getppid() != owner)
            _exit(125);
        execv(args[0], args);
        _exit(127);
    }
    int status = 0;
    struct rusage usage;
    while (wait4(child, &status, 0, &usage) != child) {
        if (errno != EINTR) return 5;
    }
    long long end = monotonic_ns();
    if (end < start) return 6;
    observed = observed && capture(siblings, count, 1, after, snapshot_ns);
    printf("%lld %ld %ld %ld\n", end - start, usage.ru_maxrss, usage.ru_minflt, usage.ru_inblock);
    write_counters(stdout, observed, siblings, count, before, (uint64_t)start, (uint64_t)end, after);
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return 7;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "--siblings")) return measure(argv + 1, NULL, 0);
    char **args = argv + 2;
    size_t count;
    struct sibling *siblings = sibling_args(&args, &count);
    if (!siblings) return 2;
    int status = measure(args, siblings, count);
    free(siblings);
    return status;
}
