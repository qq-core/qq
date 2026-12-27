/* Returned buffers can outlive their connection. Keep the size and alignment with the allocation. */
#include <sqlite3.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>

struct block {
    _Alignas(max_align_t) sqlite3_uint64 size;
};

void sqlite3_free(void *p) {
    if (p) free((struct block *)p - 1);
}

sqlite3_uint64 sqlite3_msize(void *p) {
    return p ? ((struct block *)p)[-1].size : 0;
}

void *sqlite3_realloc64(void *p, sqlite3_uint64 n) {
    if (!n) {
        sqlite3_free(p);
        return NULL;
    }
    if (n > 0x7ffffeff || n > SIZE_MAX - sizeof(struct block)) return NULL;
    struct block *b = realloc(p ? (struct block *)p - 1 : NULL, sizeof *b + (size_t)n);
    if (!b) return NULL;
    b->size = n;
    return b + 1;
}

void *sqlite3_realloc(void *p, int n) {
    return sqlite3_realloc64(p, n > 0 ? (unsigned)n : 0);
}

void *sqlite3_malloc64(sqlite3_uint64 n) {
    return sqlite3_realloc64(NULL, n);
}

void *sqlite3_malloc(int n) {
    return sqlite3_realloc(NULL, n);
}
