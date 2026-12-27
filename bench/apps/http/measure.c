// Fork here so the Python driver's resident heap never contributes to ru_maxrss.
// The parent forwards SIGTERM only after the final counter check.
#define _GNU_SOURCE
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

// Read the server after its state checks, while it still has an address space.
static long resident(pid_t pid, const char *file, const char *field) {
    char path[64], line[256];
    snprintf(path, sizeof path, "/proc/%d/%s", pid, file);
    FILE *f = fopen(path, "r");
    if (!f) return 0;
    long kib = 0;
    size_t len = strlen(field);
    while (fgets(line, sizeof line, f))
        if (!strncmp(line, field, len) && sscanf(line + len, "%ld kB", &kib) == 1) break;
    fclose(f);
    return kib;
}

int main(int argc, char **argv) {
    if (argc != 4) return 125;
    // The driver passes its PID through taskset so an early exit is observable too.
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != strtol(argv[1], NULL, 10))
        return 125;
    sigset_t events, saved;
    sigemptyset(&events);
    sigaddset(&events, SIGTERM);
    sigaddset(&events, SIGCHLD);
    if (sigprocmask(SIG_BLOCK, &events, &saved)) return 125;

    pid_t owner = getpid();
    pid_t pid = fork();
    if (pid < 0) return 125;
    if (!pid) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != owner) _exit(125);
        if (sigprocmask(SIG_SETMASK, &saved, NULL)) _exit(125);
        execv(argv[2], argv + 2);
        _exit(126);
    }

    int event, status;
    struct rusage usage;
    if (sigwait(&events, &event) || event != SIGTERM) return 125;
    long hwm = resident(pid, "status", "VmHWM:");
    long current = resident(pid, "smaps_rollup", "Rss:");
    if (kill(pid, SIGTERM) || wait4(pid, &status, 0, &usage) != pid) return 125;
    if (!WIFSIGNALED(status) || WTERMSIG(status) != SIGTERM) return 125;
    printf("RSS_KIB %ld %ld %ld\n", hwm, usage.ru_maxrss, current);
    return 0;
}
