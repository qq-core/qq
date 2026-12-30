/* Opt-in live requested bytes. Storage is separate from application blocks. */
#include <pthread.h>
#include <errno.h>

typedef struct { uintptr_t key; uint64_t size; size_t site; } QpBlock;
static pthread_mutex_t qp_lock = PTHREAD_MUTEX_INITIALIZER;
static QpBlock *qp_blocks;
static size_t qp_capacity, qp_count;
static uint64_t qp_live, qp_peak, qp_peak_count, qp_foreign, qp_failures;

static size_t qp_home(uintptr_t key) {
    key >>= 3;
    key ^= key >> 17;
    return (key * UINT64_C(0x9e3779b97f4a7c15)) & (qp_capacity - 1);
}

static size_t qp_slot(uintptr_t key) {
    size_t i = qp_home(key);
    while (qp_blocks[i].key && qp_blocks[i].key != key) i = (i + 1) & (qp_capacity - 1);
    return i;
}

static int qp_grow(void) {
    size_t n = qp_capacity ? qp_capacity * 2 : 256;
    if (n <= qp_capacity || n > SIZE_MAX / sizeof(QpBlock)) return 0;
    QpBlock *old = qp_blocks, *p = calloc(n, sizeof *p);
    if (!p) return 0;
    size_t used = qp_capacity;
    qp_capacity = n;
    qp_blocks = p;
    for (size_t i = 0; i < used; ++i) {
        if (old[i].key) p[qp_slot(old[i].key)] = old[i];
    }
    free(old);
    return 1;
}

static void qp_track(void *p, size_t n) {
    if (!p) { ++qp_failures; return; }
    if ((qp_count >= qp_capacity / 2 && !qp_grow()) || n > UINT64_MAX - qp_live) {
        qp_bad = 1;
        return;
    }
    QpStat *site = qp_current ? qp_current->stat : qp_stats;
    size_t i = qp_slot((uintptr_t)p);
    if (qp_blocks[i].key) { qp_bad = 1; return; }
    qp_blocks[i] = (QpBlock){(uintptr_t)p, n, (size_t)(site - qp_stats)};
    ++qp_count;
    qp_live += n;
    site->live += n;
    if (qp_count > qp_peak_count) qp_peak_count = qp_count;
    if (qp_live > qp_peak) qp_peak = qp_live;
    if (site->live > site->peak) site->peak = site->live;
}

static void qp_forget(uintptr_t key) {
    if (!key) return;
    if (!qp_count) { ++qp_foreign; return; }
    size_t i = qp_slot(key);
    QpBlock b = qp_blocks[i];
    if (!b.key) { ++qp_foreign; return; }
    --qp_count;
    qp_live -= b.size;
    qp_stats[b.site].live -= b.size;
    /* Closing gaps keeps lookups bounded by the current set of blocks. */
    size_t mask = qp_capacity - 1;
    for (size_t j = (i + 1) & mask; qp_blocks[j].key; j = (j + 1) & mask) {
        size_t start = qp_home(qp_blocks[j].key);
        if (((i - start) & mask) < ((j - start) & mask)) {
            qp_blocks[i] = qp_blocks[j];
            i = j;
        }
    }
    qp_blocks[i] = (QpBlock){0};
}

static inline void *qp_note(void *p, size_t n) {
    int saved = errno;
    pthread_mutex_lock(&qp_lock);
    qp_track(p, n);
    if (!qp_current) qp_finished++;
    pthread_mutex_unlock(&qp_lock);
    errno = saved;
    return p;
}

static inline void qp_free(void *p) {
    if (p) {
        if (!qp_current) qp_started++;
        pthread_mutex_lock(&qp_lock);
        qp_forget((uintptr_t)p);
        if (!qp_current) qp_finished++;
        pthread_mutex_unlock(&qp_lock);
    }
    free(p);
}

static inline void *qp_resize(void *p, size_t n) {
    uintptr_t old = (uintptr_t)p;
    pthread_mutex_lock(&qp_lock);
    void *result = realloc(p, n);
    int saved = errno;
    if (result) {
        qp_forget(old);
        qp_track(result, n);
    } else {
        ++qp_failures;
        /* A null result on a zero-size resize has no portable ownership rule. */
        if (old && !n) qp_bad = 1;
    }
    if (!qp_current) qp_finished++;
    pthread_mutex_unlock(&qp_lock);
    errno = saved;
    return result;
}
