/* Keep the allocation, error and result APIs on the same side of the C boundary. */
#include <sqlite3.h>
#include <stddef.h>
#include <string.h>
#include "builder.h"

/* sqlite3_str_new must return a usable handle even when allocation fails. */
static max_align_t failed;

static sqlite3_str *handle(sqlite3_str *s) {
    return (void *)s == &failed ? NULL : s;
}

uint8_t *qq_str_allocate(uint64_t n) {
    return sqlite3_malloc64(n);
}

bool qq_str_grow(uint8_t **data, uint64_t n) {
    uint8_t *p = sqlite3_realloc64(*data, n);
    if (p) *data = p;
    return p != NULL;
}

void qq_str_dispose(uint8_t *data) {
    sqlite3_free(data);
}

sqlite3_str *sqlite3_str_new(sqlite3 *db) {
    int limit = db ? sqlite3_limit(db, SQLITE_LIMIT_LENGTH, -1) : 1000000000;
    sqlite3_str *s = qq_str_new(limit);
    return s ? s : (sqlite3_str *)&failed;
}

void sqlite3_str_append(sqlite3_str *s, const char *z, int n) {
    if (n >= 0) qq_str_append(handle(s), (const uint8_t *)z, (unsigned)n, 0);
}

void sqlite3_str_appendall(sqlite3_str *s, const char *z) {
    qq_str_append(handle(s), (const uint8_t *)z, strlen(z), 0);
}

void sqlite3_str_appendchar(sqlite3_str *s, int n, char c) {
    if (n >= 0) qq_str_append(handle(s), NULL, (unsigned)n, (uint8_t)c);
}

static char *take(sqlite3_str *s, bool finish) {
    uint8_t *p = NULL;
    qq_str_take(handle(s), &p, finish);
    return (char *)p;
}

void sqlite3_str_reset(sqlite3_str *s) {
    sqlite3_free(take(s, false));
}

void sqlite3_str_truncate(sqlite3_str *s, int n) {
    qq_str_truncate(handle(s), n);
}

int sqlite3_str_errcode(sqlite3_str *s) {
    return qq_str_error(handle(s));
}

int sqlite3_str_length(sqlite3_str *s) {
    return qq_str_length(handle(s));
}

char *sqlite3_str_value(sqlite3_str *s) {
    return (char *)qq_str_value(handle(s));
}

char *sqlite3_str_finish(sqlite3_str *s) {
    return take(s, true);
}

void sqlite3_str_free(sqlite3_str *s) {
    sqlite3_free(sqlite3_str_finish(s));
}

void sqlite3_result_str(sqlite3_context *ctx, sqlite3_str *s, int action) {
    int rc = sqlite3_str_errcode(s);
    int n = sqlite3_str_length(s);
    if (rc == SQLITE_NOMEM) sqlite3_result_error_nomem(ctx);
    else if (rc == SQLITE_TOOBIG) sqlite3_result_error_toobig(ctx);
    else if (!n) sqlite3_result_text(ctx, "", 0, SQLITE_STATIC);
    else if (action == SQLITE_COPY) sqlite3_result_text(ctx, sqlite3_str_value(s), n, SQLITE_TRANSIENT);
    else sqlite3_result_text(ctx, take(s, false), n, sqlite3_free);
    if (action == SQLITE_FINISH) sqlite3_str_free(s);
    else if (action == SQLITE_XFER && !n) sqlite3_str_reset(s);
}

int sqlite3_stricmp(const char *a, const char *b) {
    if (!a || !b) return (a != NULL) - (b != NULL);
    return qq_str_compare((const uint8_t *)a, (const uint8_t *)b, UINT64_MAX);
}

int sqlite3_strnicmp(const char *a, const char *b, int n) {
    if (n <= 0) return 0;
    if (!a || !b) return (a != NULL) - (b != NULL);
    return qq_str_compare((const uint8_t *)a, (const uint8_t *)b, (unsigned)n);
}
