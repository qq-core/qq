#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char LOGS[] =
    "2026-12-20 INFO boot ok\n2026-12-20 WARN cache miss key=42\n"
    "2026-12-20 ERROR disk full dev=0\n2026-12-20 INFO req path=/v1 ms=3\n"
    "2026-12-20 WARN slow query ms=410\n2026-12-20 ERROR timeout peer=10\n"
    "2026-12-20 INFO gc skipped\n2026-12-20 WARN retry count=2\n"
    "2026-12-20 INFO shutdown clean\n2026-12-20 ERROR auth denied user=7\n";

static bool has_sub(const char *hay, size_t hn, const char *needle, size_t nn) {
    if (nn == 0) return true;
    if (nn > hn) return false;
    size_t candidates = hn - nn + 1;
    while (candidates != 0) {
        const char *hit = memchr(hay, (unsigned char)needle[0], candidates);
        if (!hit) return false;
        if (memcmp(hit, needle, nn) == 0) return true;
        size_t used = (size_t)(hit - hay) + 1;
        hay += used;
        candidates -= used;
    }
    return false;
}

static void filter_logs(const char *src, size_t n, const char *needle, size_t nn, uint64_t *lines, uint64_t *chars) {
    uint64_t l = 0, c = 0;
    const char *end = src + n;
    while (src != end) {
        const char *nl = memchr(src, '\n', (size_t)(end - src));
        const char *line_end = nl ? nl : end;
        size_t len = (size_t)(line_end - src);
        if (has_sub(src, len, needle, nn)) { l++; c += len; }
        src = nl ? nl + 1 : end;
    }
    *lines = l;
    *chars = c;
}

int main(int argc, char **argv) {
    const char *needle = argc > 1 ? argv[1] : "WARN";
    uint64_t reps = argc > 2 ? strtoull(argv[2], NULL, 10) : 25000ULL;
    size_t n = sizeof(LOGS) - 1, nn = strlen(needle);
    uint64_t tl = 0, tc = 0;
    for (uint64_t r = 0; r < reps; r++) {
        uint64_t l = 0, c = 0;
        filter_logs(LOGS, n, needle, nn, &l, &c);
        tl += l;
        tc += c;
    }
    printf("%llu\n", (unsigned long long)(tl * 100000ULL + tc));
    return 0;
}
