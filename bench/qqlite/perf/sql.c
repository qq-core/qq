// Link this same object against each SQLite-compatible C API.
// stdin holds integer bindings. Each batch reuses one prepared statement.
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static void fail(const char *what) {
    fprintf(stderr, "%s\n", what);
    exit(1);
}

static void check(int rc, int expected, const char *operation) {
    if (rc != expected) {
        fprintf(stderr, "%s returned %d, expected %d\n", operation, rc, expected);
        exit(1);
    }
}

#define OK(operation) check((operation), SQLITE_OK, #operation)

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) fail("clock_gettime failed");
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    const char *tail = NULL;
    OK(sqlite3_prepare_v2(db, sql, -1, &s, &tail));
    if (!s || !tail || *tail) fail("expected one SQL statement");
    return s;
}

static void pragma(sqlite3 *db, const char *sql, const char *expected) {
    sqlite3_stmt *s = prepare(db, sql);
    check(sqlite3_step(s), SQLITE_ROW, sql);
    const unsigned char *value = sqlite3_column_text(s, 0);
    if (!value || strcmp((const char *)value, expected)) fail(sql);
    check(sqlite3_step(s), SQLITE_DONE, sql);
    OK(sqlite3_finalize(s));
}

static void exec(sqlite3 *db, const char *sql) {
    OK(sqlite3_exec(db, sql, NULL, NULL, NULL));
}

struct vector {
    int64_t *data;
    size_t len, cap;
};

static void push(struct vector *v, int64_t x) {
    if (v->len == v->cap) {
        if (v->cap >= 1u << 24) fail("batch too large");
        v->cap = v->cap ? v->cap * 2 : 256;
        v->data = realloc(v->data, v->cap * sizeof *v->data);
        if (!v->data) fail("allocation failed");
    }
    v->data[v->len++] = x;
}

static void execute(sqlite3_stmt *s, int64_t key, struct vector *result) {
    OK(sqlite3_bind_int64(s, 1, key));
    int rc;
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        int width = sqlite3_column_count(s);
        if (width <= 0) fail("empty row");
        push(result, width);
        for (int i = 0; i < width; ++i) {
            if (sqlite3_column_type(s, i) != SQLITE_INTEGER) fail("expected integer column");
            push(result, sqlite3_column_int64(s, i));
        }
    }
    check(rc, SQLITE_DONE, "step");
    push(result, 0);
    OK(sqlite3_reset(s));
}

int main(int argc, char **argv) {
    if (argc != 6) fail("usage: driver DB read|read-rw|write|reopen|reopen-rw PAGE_SIZE JOURNAL SQL");
    int write = !strcmp(argv[2], "write");
    int reopen = !strcmp(argv[2], "reopen") || !strcmp(argv[2], "reopen-rw");
    int rw = write || !strcmp(argv[2], "read-rw") || !strcmp(argv[2], "reopen-rw");
    if (!rw && !reopen && strcmp(argv[2], "read")) fail("unknown operation");
    struct vector keys = {0}, result = {0};
    int64_t key;
    while (scanf("%" SCNd64, &key) == 1) push(&keys, key);
    if (!keys.len || !feof(stdin)) fail("invalid bindings");

    sqlite3 *db = NULL;
    uint64_t opened = now();
    OK(sqlite3_open_v2(argv[1], &db, rw ? SQLITE_OPEN_READWRITE : SQLITE_OPEN_READONLY, NULL));
    check(sqlite3_db_readonly(db, "main"), !rw, "main open mode");
    exec(db, "PRAGMA synchronous=FULL");
    exec(db, "PRAGMA cache_size=-2048");
    pragma(db, "PRAGMA page_size", argv[3]);
    pragma(db, "PRAGMA journal_mode", argv[4]);
    pragma(db, "PRAGMA synchronous", "2");
    pragma(db, "PRAGMA cache_size", "-2048");
    if (!strcmp(argv[4], "wal")) pragma(db, "PRAGMA wal_autocheckpoint", "1000");
    uint64_t start = reopen ? opened : now();
    if (write) exec(db, "BEGIN IMMEDIATE");
    sqlite3_stmt *s = prepare(db, argv[5]);
    for (size_t i = 0; i < keys.len; ++i) execute(s, keys.data[i], &result);
    OK(sqlite3_finalize(s));
    if (write) exec(db, "COMMIT");
    uint64_t end = now();
    OK(sqlite3_close(db));
    uint64_t closed = now();
    if (reopen) end = closed;

    // Emit each row's width and values as native signed 64-bit integers.
    // A zero ends a binding, including one that returned no rows.
    printf("%s\n%" PRIu64 " %" PRIu64 "\n", sqlite3_sourceid(), end - start, closed - opened);
    if (fwrite(result.data, sizeof *result.data, result.len, stdout) != result.len || fflush(stdout)) {
        fail("could not write the result");
    }
    free(keys.data);
    free(result.data);
    return 0;
}
