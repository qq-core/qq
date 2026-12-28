// Linux launcher. Cache preparation only visits files in the private projection.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <inttypes.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int cold;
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

struct sibling {
    int cpu;
    uint64_t busy[2], runtime[2];
};

static int collect(struct sibling *siblings, size_t count, int side, int scheduler) {
    FILE *stat = fopen(scheduler ? "/proc/schedstat" : "/proc/stat", "re");
    if (!stat) return 0;
    int version;
    if (scheduler && (fscanf(stat, "version %d", &version) != 1 || version < 15 || version > 17)) {
        fclose(stat);
        return 0;
    }
    char *line = NULL;
    size_t cap = 0, i = 0;
    while (i < count && getline(&line, &cap, stat) >= 0) {
        int cpu, offset;
        if (strncmp(line, "cpu", 3) || line[3] < '0' || line[3] > '9' ||
            sscanf(line, "cpu%d%n", &cpu, &offset) != 1 || cpu != siblings[i].cpu) continue;
        uint64_t v[8];
        int n = sscanf(line + offset,
                       " %" SCNu64 " %" SCNu64 " %" SCNu64 " %" SCNu64
                       " %" SCNu64 " %" SCNu64 " %" SCNu64 " %" SCNu64,
                       &v[0], &v[1], &v[2], &v[3], &v[4], &v[5], &v[6], &v[7]);
        if (scheduler) {
            // The seventh per-CPU schedstat field is cumulative task runtime in ns.
            if (n < 7) break;
            siblings[i].runtime[side] = v[6];
        } else {
            // Exclude idle and iowait. Guest time is already included in user and nice.
            if (n != 8) break;
            siblings[i].busy[side] = v[0] + v[1] + v[2] + v[5] + v[6] + v[7];
        }
        i++;
    }
    free(line);
    fclose(stat);
    return i == count;
}

static int capture(struct sibling *siblings, size_t count, int side, uint64_t *bounds) {
    bounds[0] = now();
    int ok = collect(siblings, count, side, 0) && collect(siblings, count, side, 1);
    bounds[1] = now();
    return ok;
}

static int set_cpus(struct sibling *siblings, size_t count, char **args) {
    for (size_t i = 0; i < count; i++) {
        char *tail;
        errno = 0;
        long cpu = strtol(args[i], &tail, 10);
        if (errno || tail == args[i] || *tail || cpu < 0 || cpu > INT_MAX ||
            (i && cpu <= siblings[i - 1].cpu)) return 0;
        siblings[i].cpu = (int)cpu;
    }
    return 1;
}

static int measure(char **args, struct sibling *siblings, size_t count) {
    long system_page_size = sysconf(_SC_PAGESIZE);
    if (system_page_size <= 0) return 125;
    page_size = (size_t)system_page_size;
    if (nftw(".", prepare, 32, FTW_PHYS) || !pages) return 125;
    uint64_t before[2], after[2];
    int observed = count && capture(siblings, count, 0, before);
    uint64_t start = now();
    pid_t pid = fork();
    if (pid < 0) return 125;
    if (!pid) {
        alarm(180);
        execv(args[0], args);
        _exit(126);
    }
    int status;
    struct rusage u;
    if (wait4(pid, &status, 0, &u) != pid) return 125;
    uint64_t end = now();
    observed = observed && capture(siblings, count, 1, after);
    if (!WIFEXITED(status) || WEXITSTATUS(status)) return 1;
    fprintf(stderr, "%" PRIu64 " %ld %ld %ld %zu %zu %zu\n",
            end - start, u.ru_maxrss, u.ru_nivcsw, u.ru_inblock, files, pages, resident);
    if (observed) {
        fprintf(stderr, "%" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
                before[0], before[1], start, end, after[0], after[1]);
        for (size_t i = 0; i < count; i++) {
            const struct sibling *s = &siblings[i];
            fprintf(stderr, "%d %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
                    s->cpu, s->busy[0], s->runtime[0], s->busy[1], s->runtime[1]);
        }
    } else if (count) {
        fputs("unavailable\n", stderr);
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 3 || (strcmp(argv[1], "cold") && strcmp(argv[1], "warm"))) return 125;
    cold = !strcmp(argv[1], "cold");
    if (strcmp(argv[2], "--siblings")) return measure(argv + 2, NULL, 0);
    int end = 3;
    while (end < argc && strcmp(argv[end], "--")) end++;
    if (end == 3 || end >= argc - 1) return 125;
    size_t count = (size_t)(end - 3);
    struct sibling *siblings = calloc(count, sizeof(*siblings));
    if (!siblings) return 125;
    int status = set_cpus(siblings, count, argv + 3) ? measure(argv + end + 1, siblings, count) : 125;
    free(siblings);
    return status;
}
