// Linux launcher. Cache preparation only visits files in the private projection.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "../sibling_counters.h"

static int cold;
static uid_t caller;
static size_t page_size, files, pages, resident;

static int prepare(const char *path, const struct stat *st, int type, struct FTW *info) {
    (void)info;
    if (type == FTW_D) return 0;
    if (type != FTW_F || !S_ISREG(st->st_mode)) return 1;
    files++;
    size_t size = st->st_size;
    if (!size) return 0;
    int fd = open(path, O_RDONLY | O_NOFOLLOW);
    if (fd < 0) return 1;
    unsigned char *vec = NULL;
    void *addr = MAP_FAILED;
    int failed = 1;
    // Linux can report every page resident when the caller neither owns the file nor has write access.
    if (st->st_uid != caller && faccessat(fd, "", W_OK, AT_EACCESS | AT_EMPTY_PATH)) {
        fputs("Cache measurement requires file ownership or write access\n", stderr);
        goto done;
    }
    if (cold && posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)) goto done;
    size_t count = 1 + (size - 1) / page_size;
    addr = mmap(NULL, size, PROT_NONE, MAP_PRIVATE, fd, 0);
    if (addr == MAP_FAILED) goto done;
    vec = malloc(count);
    if (!vec || mincore(addr, size, vec)) goto done;
    size_t cached = 0;
    for (size_t i = 0; i < count; i++) cached += vec[i] & 1;
    if (!cold && cached < count) {
        static unsigned char buf[65536];
        ssize_t n;
        do n = read(fd, buf, sizeof(buf)); while (n > 0);
        if (n < 0 || mincore(addr, size, vec)) goto done;
        cached = 0;
        for (size_t i = 0; i < count; i++) cached += vec[i] & 1;
    }
    pages += count;
    resident += cached;
    failed = 0;
done:
    free(vec);
    if (addr != MAP_FAILED && munmap(addr, size)) failed = 1;
    if (close(fd)) failed = 1;
    return failed;
}

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) _exit(125);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static int measure(char **args, struct sibling *siblings, size_t count) {
    long system_page_size = sysconf(_SC_PAGESIZE);
    if (system_page_size <= 0) return 125;
    page_size = (size_t)system_page_size;
    caller = geteuid();
    if (nftw(".", prepare, 32, FTW_PHYS) || !pages) return 125;
    uint64_t before[2], after[2];
    int observed = count && capture(siblings, count, 0, before, now);
    pid_t owner = getpid();
    uint64_t start = now();
    pid_t pid = fork();
    if (pid < 0) return 125;
    if (!pid) {
        // Stop the search when the launcher dies, including before this registration.
        if (prctl(PR_SET_PDEATHSIG, (unsigned long)SIGKILL, 0UL, 0UL, 0UL) || getppid() != owner) _exit(125);
        alarm(180);
        execv(args[0], args);
        _exit(126);
    }
    int status;
    struct rusage u;
    if (wait4(pid, &status, 0, &u) != pid) return 125;
    uint64_t end = now();
    observed = observed && capture(siblings, count, 1, after, now);
    if (!WIFEXITED(status) || WEXITSTATUS(status)) return 1;
    fprintf(stderr, "%" PRIu64 " %ld %ld %ld %zu %zu %zu\n",
            end - start, u.ru_maxrss, u.ru_nivcsw, u.ru_inblock, files, pages, resident);
    write_counters(stderr, observed, siblings, count, before, start, end, after);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 3 || (strcmp(argv[1], "cold") && strcmp(argv[1], "warm"))) return 125;
    cold = !strcmp(argv[1], "cold");
    if (strcmp(argv[2], "--siblings")) return measure(argv + 2, NULL, 0);
    char **args = argv + 3;
    size_t count;
    struct sibling *siblings = sibling_args(&args, &count);
    if (!siblings) return 125;
    int status = measure(args, siblings, count);
    free(siblings);
    return status;
}
