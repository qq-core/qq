/* A window failure can run nested SQL from both xFinal and the previous result's destructor. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct trace {
    sqlite3 *db;
    sqlite3_stmt *other;
    int opens, closes, results, frees, nesting, drops, bound, closing;
    int fail, pointer;
};

struct group {
    int sum;
    struct group *self;
};

struct result {
    char digits[32];
    struct trace *trace;
};

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    CHECK(!sqlite3_prepare_v2(db, sql, -1, &s, NULL) && s);
    return s;
}

static void nested(struct trace *t, int aggregate) {
    CHECK(!t->closing && !t->drops);
    ++t->nesting;
    sqlite3_stmt *s = prepare(t->db, aggregate ? "SELECT moving(9)" : "SELECT 9");
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 9);
    CHECK(!sqlite3_finalize(s));
    --t->nesting;
}

static void discard(void *p) {
    struct result *r = p;
    struct trace *t = r->trace;
    CHECK(!t->drops && t->frees < t->results);
    ++t->frees;
    if (!t->closing) nested(t, 0);
    free(r);
}

static void bound_drop(void *p) {
    struct result *r = p;
    ++r->trace->bound;
    free(r);
}

static struct result *make(struct trace *t, int x) {
    struct result *r = malloc(sizeof *r);
    CHECK(r);
    r->trace = t;
    snprintf(r->digits, sizeof r->digits, "%d", x);
    return r;
}

static struct group *group(sqlite3_context *c, char phase) {
    struct trace *t = sqlite3_user_data(c);
    CHECK(t && !t->drops && t->db == sqlite3_context_db_handle(c));
    struct group *a = sqlite3_aggregate_context(c, 0);
    if (!a) {
        CHECK(phase == 's');
        a = sqlite3_aggregate_context(c, sizeof *a);
        CHECK(a && !a->sum && !a->self);
        a->self = a;
        ++t->opens;
    }
    CHECK(a->self == a && sqlite3_aggregate_context(c, 0) == a);
    if (!t->nesting) printf(" %c%d", phase, sqlite3_aggregate_count(c));
    return a;
}

static void step(sqlite3_context *c, int n, sqlite3_value **v) {
    CHECK(n == 1);
    group(c, 's')->sum += sqlite3_value_int(v[0]);
}

static void inverse(sqlite3_context *c, int n, sqlite3_value **v) {
    CHECK(n == 1);
    struct trace *t = sqlite3_user_data(c);
    struct group *a = group(c, 'i');
    int x = sqlite3_value_int(v[0]);
    nested(t, 1);
    CHECK(sqlite3_value_int(v[0]) == x && sqlite3_aggregate_context(c, 0) == a);
    a->sum -= x;
    if (t->fail) {
        sqlite3_result_error(c, "inverse failed", -1);
        nested(t, 0);
    }
}

static void emit(sqlite3_context *c) {
    struct trace *t = sqlite3_user_data(c);
    struct result *r = make(t, group(c, 'v')->sum);
    ++t->results;
    if (t->pointer) sqlite3_result_pointer(c, r, "sample", discard);
    else sqlite3_result_text(c, r->digits, -1, discard);
}

static void finish(sqlite3_context *c) {
    struct trace *t = sqlite3_user_data(c);
    struct group *a = group(c, 'f');
    ++t->closes;
    if (t->other) {
        sqlite3_stmt *s = t->other;
        t->other = NULL;
        CHECK(!sqlite3_finalize(s));
        CHECK(!t->drops && sqlite3_aggregate_context(c, 0) == a);
    }
    if (t->fail && !t->nesting) {
        nested(t, 0);
        sqlite3_result_error(c, "ignored final", -1);
    } else sqlite3_result_int(c, a->sum);
    a->self = NULL;
}

static void drop(void *p) {
    struct trace *t = p;
    CHECK(!t->drops && t->opens == t->closes && t->results == t->frees);
    ++t->drops;
}

static void bind_zero(sqlite3_stmt *s, struct trace *t) {
    struct result *r = make(t, 0);
    CHECK(!sqlite3_bind_text(s, 1, r->digits, -1, bound_drop));
}

static void error(sqlite3 *db) {
    CHECK(sqlite3_errcode(db) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "inverse failed"));
}

static void run(sqlite3_stmt *s, struct trace *t, int fail, int pointer) {
    printf("fail=%d ptr=%d", fail, pointer);
    t->fail = fail;
    t->pointer = pointer;
    bind_zero(s, t);
    int rc, rows = 0;
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        ++rows;
        if (rows == 1) CHECK(!sqlite3_clear_bindings(s));
        CHECK(t->results - t->frees == 1);
        if (pointer) CHECK(sqlite3_column_type(s, 0) == SQLITE_NULL);
        else CHECK(sqlite3_column_int(s, 0) == 2 * rows - 1);
    }
    CHECK(rows == (fail ? 2 : 4));
    CHECK(rc == (fail ? SQLITE_ERROR : SQLITE_DONE));
    if (fail) error(t->db);
    CHECK(sqlite3_reset(s) == (fail ? SQLITE_ERROR : SQLITE_OK));
    if (fail) error(t->db);
    CHECK(t->opens == t->closes && t->results == t->frees && !t->drops);
    printf(" rows=%d opened=%d released=%d\n", rows, t->opens, t->frees);
}

int main(void) {
    struct trace t = {0};
    CHECK(!sqlite3_open(":memory:", &t.db));
    CHECK(!sqlite3_create_window_function(t.db, "moving", 1, SQLITE_UTF8, &t, step, finish, emit, inverse, drop));
    const char *sql = "WITH d(x) AS (VALUES(1),(2),(3),(4)) "
                      "SELECT moving(x+?1) OVER (ORDER BY x ROWS 1 PRECEDING) FROM d";
    sqlite3_stmt *s = prepare(t.db, sql);
    run(s, &t, 1, 0);
    run(s, &t, 0, 0);
    run(s, &t, 1, 1);
    run(s, &t, 0, 1);
    t.pointer = 0;
    bind_zero(s, &t);
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    sqlite3_stmt *other = prepare(t.db, sql);
    bind_zero(other, &t);
    CHECK(sqlite3_step(other) == SQLITE_ROW);
    t.other = other;
    t.closing = 1;
    CHECK(!sqlite3_close_v2(t.db) && !t.drops);
    CHECK(!sqlite3_finalize(s));
    CHECK(t.drops == 1 && !t.other && t.opens == t.closes && t.results == t.frees && t.bound == 6);
    puts(" nested close OK");
    return 0;
}
