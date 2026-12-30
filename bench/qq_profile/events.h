/* Compiled only in a separate diagnostic build. */
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <inttypes.h>

typedef _Atomic uint64_t QpCount;
typedef struct {
    QpCount calls, alloc, realloc, bytes, subtree;
#if QP_TIMED
    QpCount self, total;
#endif
#if QP_LIVE
    uint64_t live, peak;
#endif
} QpStat;
static QpStat qp_stats[QP_COUNT];
static QpCount qp_started, qp_finished;
static _Atomic int qp_bad;

typedef struct QpFrame {
    struct QpFrame *caller;
    QpStat *stat;
    uint64_t children;
#if QP_TIMED
    uint64_t start, nested;
#endif
} QpFrame;

static _Thread_local QpFrame *qp_current;
static _Thread_local uint64_t qp_bytes;

#if QP_TIMED
#include <time.h>
static inline uint64_t qp_now(void) {
#if defined(__APPLE__) && defined(CLOCK_UPTIME_RAW)
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0) __builtin_trap();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
#endif
}
#endif

static inline void qp_add(QpCount *c, uint64_t n) {
    if (atomic_fetch_add_explicit(c, n, memory_order_relaxed) > UINT64_MAX - n) qp_bad = 1;
}

static inline void qp_enter(QpFrame *f, unsigned id) {
    f->caller = qp_current;
    if (!f->caller) qp_started++;
    f->stat = &qp_stats[id];
    f->children = qp_bytes;
    qp_current = f;
#if QP_TIMED
    f->nested = 0;
    f->start = qp_now();
#endif
}

static inline void qp_leave(QpFrame *f) {
#if QP_TIMED
    uint64_t total = qp_now() - f->start;
    if (f->caller) f->caller->nested += total;
    qp_add(&f->stat->self, total - f->nested);
    qp_add(&f->stat->total, total);
#endif
    qp_current = f->caller;
    qp_add(&f->stat->calls, 1);
    if (qp_bytes != f->children) qp_add(&f->stat->subtree, qp_bytes - f->children);
    if (!f->caller) qp_finished++;
}

static inline void qp_request(uint64_t bytes, int resize) {
#if QP_LIVE
    if (!qp_current) qp_started++;
#endif
    QpStat *s = qp_current ? qp_current->stat : &qp_stats[0];
    qp_add(resize ? &s->realloc : &s->alloc, 1);
    qp_add(&s->bytes, bytes);
    if (qp_bytes > UINT64_MAX - bytes) qp_bad = 1;
    qp_bytes += bytes;
}

#if QP_LIVE
#include "live.h"
#endif

__attribute__((destructor)) static void qp_finish(void) {
    FILE *f = fopen(QP_OUT, "wx");
    if (!f) return;
    /* Check outermost entries around the entire snapshot, including worker threads. */
    uint64_t finished = qp_finished;
#if QP_LIVE
    if (pthread_mutex_trylock(&qp_lock) != 0) {
        fputs("incomplete\n", f);
        fclose(f);
        return;
    }
    fprintf(f, "heap %"PRIu64" %"PRIu64" %zu %"PRIu64" %"PRIu64" %"PRIu64" %zu\n",
            qp_live, qp_peak, qp_count, qp_peak_count, qp_foreign, qp_failures, qp_capacity * sizeof(QpBlock));
#endif
    for (unsigned i = 0; i < QP_COUNT; i++) {
        QpStat *s = &qp_stats[i];
        if (!s->calls && !s->alloc && !s->realloc) continue;
        fprintf(f, "%u %"PRIu64" %"PRIu64" %"PRIu64" %"PRIu64" %"PRIu64,
                i, s->calls, s->alloc, s->realloc, s->bytes, s->subtree);
#if QP_TIMED
        fprintf(f, " %"PRIu64" %"PRIu64, s->self, s->total);
#endif
#if QP_LIVE
        fprintf(f, " %"PRIu64" %"PRIu64, s->live, s->peak);
#endif
        fputc('\n', f);
    }
    fputs(qp_started == finished && !qp_bad ? "done\n" : "incomplete\n", f);
#if QP_LIVE
    pthread_mutex_unlock(&qp_lock);
#endif
    fclose(f);
}

/* Cover generated runtime requests as well as QQ buffers. */
#if QP_LIVE
#define free(p) qp_free(p)
#else
#define qp_note(p, n) (p)
#define qp_resize(p, n) realloc(p, n)
#endif
static inline void *qp_malloc(size_t n) { qp_request(n, 0); return qp_note(malloc(n), n); }
static inline void *qp_calloc(size_t n, size_t size) {
    if (n && size > SIZE_MAX / n) qp_bad = 1;
    qp_request(n * size, 0);
    return qp_note(calloc(n, size), n * size);
}
static inline void *qp_realloc(void *p, size_t n) { qp_request(n, 1); return qp_resize(p, n); }
#define malloc(n) qp_malloc(n)
#define calloc(n, size) qp_calloc(n, size)
#define realloc(p, n) qp_realloc(p, n)
