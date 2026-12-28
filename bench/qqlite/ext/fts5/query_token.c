/* SPDX-License-Identifier: Apache-2.0 */
#include <sqlite3.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(test) do { \
    if (!(test)) { fprintf(stderr, "%d: %s\n", __LINE__, #test); exit(EXIT_FAILURE); } \
} while (0)

typedef struct {
    sqlite3 *db;
    int nested;
} Probe;

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = NULL;
    const int rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc != SQLITE_OK) fprintf(stderr, "%s\n", sqlite3_errmsg(db));
    CHECK(rc == SQLITE_OK && stmt);
    return stmt;
}

static void exec(sqlite3 *db, const char *sql) {
    const int rc = sqlite3_exec(db, sql, NULL, NULL, NULL);
    if (rc != SQLITE_OK) fprintf(stderr, "%s\n", sqlite3_errmsg(db));
    CHECK(rc == SQLITE_OK);
}

static void token(const Fts5ExtensionApi *api, Fts5Context *ctx, int phrase, int index, int valid) {
    const char *sentinel = "?";
    const char *text = sentinel;
    int n = 1;
    const int rc = api->xQueryToken(ctx, phrase, index, &text, &n);
    CHECK(rc == (valid ? SQLITE_OK : SQLITE_RANGE));
    if (valid) CHECK(text && n > 0 && n < 32);
    /* SQLite 3.55.0 preserves the output sentinels on SQLITE_RANGE. */
    else CHECK(text == sentinel && n == 1);
    printf(" %d,%d=%d,%d:", phrase, index, rc, n);
    for (int i = 0; i < n; ++i) printf("%02x", (unsigned)(unsigned char)text[i]);
}

static void reenter(Probe *p, const Fts5ExtensionApi *api, Fts5Context *ctx, int phrase) {
    const char *held = NULL;
    int n = 0;
    CHECK(api->xQueryToken(ctx, phrase, 0, &held, &n) == SQLITE_OK && held);
    char saved[32];
    CHECK(n > 0 && (size_t)n <= sizeof saved);
    memcpy(saved, held, (size_t)n);
    ++p->nested;
    sqlite3_stmt *inner = prepare(p->db, "SELECT probe_tokens(ft) FROM ft('fast*') LIMIT 1");
    CHECK(sqlite3_step(inner) == SQLITE_ROW && sqlite3_column_int(inner, 0) == 1);
    CHECK(sqlite3_finalize(inner) == SQLITE_OK);
    --p->nested;
    CHECK(memcmp(saved, held, (size_t)n) == 0);
    const char *again = NULL;
    int size = -1;
    CHECK(api->xQueryToken(ctx, phrase, 0, &again, &size) == SQLITE_OK && again);
    CHECK(size == n && memcmp(saved, again, (size_t)n) == 0);
}

static void probe(const Fts5ExtensionApi *api, Fts5Context *ctx, sqlite3_context *out,
                  int argc, sqlite3_value **argv) {
    (void)argv;
    CHECK(argc == 0 && api->iVersion >= 3 && api->xQueryToken);
    Probe *p = api->xUserData(ctx);
    CHECK(p);
    const int phrases = api->xPhraseCount(ctx);
    if (!p->nested) {
        printf("row=%lld phrases=%d", (long long)api->xRowid(ctx), phrases);
        int first = -1;
        for (int i = 0; i < phrases; ++i) {
            const int size = api->xPhraseSize(ctx, i);
            if (first < 0 && size > 0) first = i;
            for (int j = 0; j <= size; ++j) token(api, ctx, i, j, j < size);
        }
        token(api, ctx, -1, 0, 0);
        token(api, ctx, phrases, 0, 0);
        token(api, ctx, INT_MAX, INT_MAX, 0);
        if (first >= 0) {
            token(api, ctx, first, -1, 0);
            token(api, ctx, first, INT_MAX, 0);
            reenter(p, api, ctx, first);
        }
        putchar('\n');
    } else {
        const char *text = NULL;
        int n = 0;
        CHECK(phrases == 1 && api->xQueryToken(ctx, 0, 0, &text, &n) == SQLITE_OK);
        CHECK(text && n == 4 && !memcmp(text, "fast", 4));
    }
    sqlite3_result_int(out, phrases);
}

static void query(sqlite3 *db, const char *sql, const char *expr) {
    puts(expr ? expr : sql);
    sqlite3_stmt *stmt = prepare(db, sql);
    if (expr) CHECK(sqlite3_bind_text(stmt, 1, expr, -1, SQLITE_STATIC) == SQLITE_OK);
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {}
    if (rc != SQLITE_DONE) fprintf(stderr, "%s\n", sqlite3_errmsg(db));
    CHECK(rc == SQLITE_DONE && sqlite3_finalize(stmt) == SQLITE_OK);
}

static void changing_constraints(sqlite3 *db) {
    exec(db, "CREATE TABLE terms(id INTEGER PRIMARY KEY, q, r);"
         "INSERT INTO terms VALUES(1,'\"RUNNING FAST\" OR missing','run*'),"
         "(2,'FAST*','runner'),(3,'RUNNING','r*'),(4,'\"RUNNING FAST\" OR missing','run*')");
    query(db, "SELECT probe_tokens(ft) FROM terms CROSS JOIN ft(terms.q) WHERE ft MATCH terms.r "
        "ORDER BY terms.id,ft.rowid", NULL);
    query(db, "SELECT probe_tokens(ft) FROM terms CROSS JOIN ft WHERE ft MATCH terms.q AND ft MATCH terms.r "
        "ORDER BY terms.id,ft.rowid", NULL);
}

static void verify(const char *mode) {
    const int full = !strcmp(mode, "full") || !strcmp(mode, "full-contentless");
    const int stored = !strstr(mode, "-contentless");
    const int column = !strcmp(mode, "column") || !strcmp(mode, "column-contentless");
    const int none = !strcmp(mode, "none") || !strcmp(mode, "none-contentless");
    const int data = !strcmp(mode, "data");
    CHECK(full || column || none || data);
    char schema[160];
    const int bytes = snprintf(schema, sizeof schema,
        "CREATE VIRTUAL TABLE ft USING fts5(a,b,tokenize='porter unicode61'%s%s)",
        column ? ",detail=column" : none ? ",detail=none" : "",
        !stored ? ",content=''" : data ? ",tokendata=1" : "");
    CHECK(bytes > 0 && (size_t)bytes < sizeof schema);
    sqlite3 *db = NULL;
    CHECK(sqlite3_open(":memory:", &db) == SQLITE_OK);
    exec(db, schema);
    exec(db, "INSERT INTO ft VALUES('Runner running fast','ra\xc3\xa9s'),('Running faster','runs')");
    fts5_api *api = NULL;
    sqlite3_stmt *stmt = prepare(db, "SELECT fts5(?1)");
    CHECK(sqlite3_bind_pointer(stmt, 1, &api, "fts5_api_ptr", NULL) == SQLITE_OK);
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && api && sqlite3_finalize(stmt) == SQLITE_OK);
    Probe p = {.db = db};
    CHECK(api->xCreateFunction(api, "probe_tokens", &p, probe, NULL) == SQLITE_OK);
    const char *match = "SELECT probe_tokens(ft) FROM ft(?1) ORDER BY rowid";
    query(db, match, "RUNNINGS OR r* OR RA\xc3\x89S");
    if (full || data) query(db, match, "\"RUNNING FAST\" OR missing");
    query(db, match, "\"\" OR running");
    query(db, match, "\"\" \"\" fast*");
    query(db, "SELECT probe_tokens(ft) FROM ft WHERE ft MATCH 'run*' AND ft MATCH 'fast*' ORDER BY rowid", NULL);
    if (!strcmp(mode, "full")) changing_constraints(db);
    CHECK(sqlite3_close(db) == SQLITE_OK);
}

int main(void) {
    const char *modes[] = {"full", "column", "none", "full-contentless", "column-contentless",
                           "none-contentless", "data"};
    for (size_t i = 0; i < sizeof modes / sizeof *modes; ++i) {
        puts(modes[i]);
        verify(modes[i]);
    }
    return 0;
}
