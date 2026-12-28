// Linux CPU counter evidence for single-process timing launchers.
#ifndef QQ_BENCH_SIBLING_COUNTERS_H
#define QQ_BENCH_SIBLING_COUNTERS_H

#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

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

static int capture(struct sibling *siblings, size_t count, int side, uint64_t *bounds, uint64_t (*clock_ns)(void)) {
    bounds[0] = clock_ns();
    int ok = collect(siblings, count, side, 0) && collect(siblings, count, side, 1);
    bounds[1] = clock_ns();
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

static struct sibling *sibling_args(char ***args, size_t *count) {
    char **first = *args, **end = first;
    while (*end && strcmp(*end, "--")) end++;
    if (end == first || !*end || !end[1]) return NULL;
    size_t n = (size_t)(end - first);
    struct sibling *siblings = calloc(n, sizeof(*siblings));
    if (!siblings) return NULL;
    if (!set_cpus(siblings, n, first)) {
        free(siblings);
        return NULL;
    }
    *args = end + 1;
    *count = n;
    return siblings;
}

static void write_counters(FILE *stream, int observed, const struct sibling *siblings, size_t count,
                           const uint64_t *before, uint64_t start, uint64_t end, const uint64_t *after) {
    if (observed) {
        fprintf(stream, "%" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
                before[0], before[1], start, end, after[0], after[1]);
        for (size_t i = 0; i < count; i++) {
            const struct sibling *s = &siblings[i];
            fprintf(stream, "%d %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
                    s->cpu, s->busy[0], s->runtime[0], s->busy[1], s->runtime[1]);
        }
    } else if (count) {
        fputs("unavailable\n", stream);
    }
}

#endif
