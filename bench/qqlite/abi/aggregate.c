/* Run the same aggregate and sliding-window callbacks in each library. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct trace {
    sqlite3 *db;
    int opened, closed, empty, steps, inverse, values, dropped;
    int cancel;
};

struct group {
    struct trace *owner;
    sqlite3_int64 total;
    int count, failed;
    char *storage;
};

static struct trace *trace(sqlite3_context *ctx) {
    struct trace *t = sqlite3_user_data(ctx);
    CHECK(t && t->db == sqlite3_context_db_handle(ctx) && !t->dropped);
    return t;
}

static void drop(void *user) {
    struct trace *t = user;
    CHECK(t && !t->dropped && t->opened == t->closed);
    ++t->dropped;
}

static void step(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct trace *t = trace(ctx);
    CHECK(argc == 1);
    struct group *g = sqlite3_aggregate_context(ctx, sizeof *g);
    CHECK(g && g == sqlite3_aggregate_context(ctx, 0));
    if (!g->owner) {
        CHECK(!g->total && !g->count && !g->failed && !g->storage);
        ++t->opened;
        g->owner = t;
        g->storage = malloc(1);
        CHECK(g->storage);
        *g->storage = 'x';
    }
    CHECK(g->owner == t && !g->failed && *g->storage == 'x');
    ++t->steps;
    if (t->cancel) {
        t->cancel = 0;
        sqlite3_interrupt(t->db);
    }
    if (sqlite3_value_type(argv[0]) == SQLITE_NULL) return;
    sqlite3_int64 x = sqlite3_value_int64(argv[0]);
    if (x < 0) {
        g->failed = 1;
        sqlite3_result_error(ctx, "negative input", -1);
        return;
    }
    g->total += x;
    ++g->count;
}

static void inverse(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct trace *t = trace(ctx);
    struct group *g = sqlite3_aggregate_context(ctx, 0);
    CHECK(argc == 1 && g && g->owner == t && !g->failed);
    ++t->inverse;
    if (sqlite3_value_type(argv[0]) == SQLITE_NULL) return;
    CHECK(g->count > 0);
    g->total -= sqlite3_value_int64(argv[0]);
    --g->count;
}

static void emit(sqlite3_context *ctx, const struct group *g) {
    if (g && g->count) sqlite3_result_int64(ctx, g->total);
    else sqlite3_result_null(ctx);
}

static void value(sqlite3_context *ctx) {
    struct trace *t = trace(ctx);
    struct group *g = sqlite3_aggregate_context(ctx, 0);
    CHECK(!g || (g->owner == t && !g->failed && *g->storage == 'x'));
    ++t->values;
    emit(ctx, g);
}

static void finish(sqlite3_context *ctx) {
    struct trace *t = trace(ctx);
    struct group *g = sqlite3_aggregate_context(ctx, 0);
    if (!g) {
        ++t->empty;
        sqlite3_result_null(ctx);
        return;
    }
    CHECK(g->owner == t && g->storage && *g->storage == 'x');
    if (!g->failed) emit(ctx, g);
    free(g->storage);
    g->storage = NULL;
    ++t->closed;
}

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &s, NULL);
    if (rc) fprintf(stderr, "%s => %s\n", sql, sqlite3_errmsg(db));
    CHECK(rc == SQLITE_OK && s);
    return s;
}

static void row(sqlite3_stmt *s, sqlite3_int64 expected) {
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    if (expected < 0) CHECK(sqlite3_column_type(s, 0) == SQLITE_NULL);
    else CHECK(sqlite3_column_type(s, 0) == SQLITE_INTEGER && sqlite3_column_int64(s, 0) == expected);
}

static void done(sqlite3_stmt *s, const struct trace *t) {
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_finalize(s));
    CHECK(t->opened == t->closed && !t->dropped);
}

static void groups(sqlite3 *db, struct trace *t) {
    sqlite3_stmt *s = prepare(db, "SELECT tally(1) WHERE 0");
    row(s, -1);
    done(s, t);
    CHECK(t->empty == 1 && !t->steps);
    s = prepare(db, "WITH d(k,x) AS (VALUES(1,4294967296),(2,-9),(1,3),(3,NULL),(1,3)) "
                    "SELECT tally(DISTINCT x) FILTER (WHERE x IS NULL OR x>=0) FROM d GROUP BY k ORDER BY k");
    row(s, 4294967299LL);
    row(s, -1);
    row(s, -1);
    done(s, t);
    CHECK(t->empty == 2 && t->opened == 2 && t->steps == 3);

    s = prepare(db, "WITH d(x) AS (VALUES(2),(?1),(5)) SELECT tally(x) FROM d");
    CHECK(!sqlite3_bind_int(s, 1, -1));
    CHECK(sqlite3_step(s) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "negative input"));
    CHECK(sqlite3_reset(s) == SQLITE_ERROR && t->opened == 3 && t->closed == 3);
    CHECK(!sqlite3_bind_int(s, 1, 3));
    row(s, 10);
    done(s, t);

    s = prepare(db, "WITH RECURSIVE d(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM d WHERE x<100) "
                    "SELECT tally(x) FROM d");
    t->cancel = 1;
    CHECK(sqlite3_step(s) == SQLITE_INTERRUPT && !t->cancel);
    CHECK(sqlite3_reset(s) == SQLITE_INTERRUPT && t->opened == t->closed);
    row(s, 5050);
    done(s, t);
}

static void windows(sqlite3 *db, struct trace *t) {
    sqlite3_stmt *s = prepare(db, "WITH d(k,i,x) AS (VALUES(1,1,2),(1,2,-1),(1,3,5),(1,4,7),(2,1,11),(2,2,13)) "
                                 "SELECT rolling(x) FILTER (WHERE x>=0) OVER (PARTITION BY k ORDER BY i "
                                 "ROWS 1 PRECEDING) FROM d ORDER BY k,i");
    const int expected[] = {2, 2, 5, 12, 11, 24};
    for (int i = 0; i < 6; ++i) row(s, expected[i]);
    done(s, t);
    CHECK(t->steps == 5 && t->inverse == 1 && t->values == 6 && t->opened == 2);
    s = prepare(db, "WITH d(x) AS (VALUES(2),(5),(7)) SELECT rolling(x) OVER (ORDER BY x "
                    "ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING) FROM d ORDER BY x");
    row(s, -1);
    row(s, 2);
    row(s, 5);
    done(s, t);
    s = prepare(db, "WITH d(x) AS (VALUES(2),(5),(7)) SELECT rolling(x) OVER (ORDER BY x "
                    "ROWS BETWEEN CURRENT ROW AND 1 FOLLOWING) FROM d ORDER BY x");
    int before = t->closed;
    row(s, 7);
    CHECK(!sqlite3_reset(s) && t->closed == before + 1 && t->opened == t->closed);
    row(s, 7);
    CHECK(!sqlite3_close_v2(db) && !t->dropped);
    CHECK(!sqlite3_finalize(s) && t->closed == before + 2 && t->dropped == 1);
}

int main(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open(":memory:", &db));
    struct trace agg = {.db = db}, win = {.db = db}, invalid = {.db = db};
    CHECK(sqlite3_create_window_function(db, "rolling", 1, SQLITE_UTF8, &invalid, step, finish, value,
                                         NULL, drop) == SQLITE_MISUSE);
    CHECK(invalid.dropped == 1);
    CHECK(!sqlite3_create_function_v2(db, "tally", 1, SQLITE_UTF8, &agg, NULL, step, finish, drop));
    CHECK(!sqlite3_create_window_function(db, "rolling", 1, SQLITE_UTF8, &win, step, finish, value, inverse, drop));
    groups(db, &agg);
    windows(db, &win);
    CHECK(agg.dropped == 1 && win.dropped == 1);
    puts("PASS aggregates, sliding windows, cancellation and callback lifetimes");
    return 0;
}
