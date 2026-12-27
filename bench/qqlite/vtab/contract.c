/* A read-only eponymous table. Compile the same client against both libraries. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct trace {
    int connected, disconnected, dropped;
    int plans, ordered, reversed, filters;
    int opened, closed, live;
};

struct ticks {
    sqlite3_vtab v;
    struct trace *events;
};

struct cursor {
    sqlite3_vtab_cursor v;
    sqlite3_int64 offset;
    int count, position, reverse;
};

static void release(void *user) {
    struct trace *t = user;
    CHECK(!t->live && t->connected == t->disconnected && t->opened == t->closed);
    ++t->dropped;
}

static int connect_ticks(sqlite3 *db, void *user, int argc, const char *const *argv, sqlite3_vtab **out, char **err) {
    (void)err;
    CHECK(argc == 3 && !strcmp(argv[0], "ticks") && !strcmp(argv[1], "main") && !strcmp(argv[2], "ticks"));
    int rc = sqlite3_declare_vtab(db, "CREATE TABLE t(tick INTEGER, n INTEGER HIDDEN, start INTEGER HIDDEN)");
    if (rc) return rc;
    struct ticks *table = calloc(1, sizeof *table);
    if (!table) return SQLITE_NOMEM;
    table->events = user;
    ++table->events->connected;
    *out = &table->v;
    return SQLITE_OK;
}

static int disconnect_ticks(sqlite3_vtab *v) {
    struct ticks *table = (struct ticks *)v;
    CHECK(!table->events->live);
    ++table->events->disconnected;
    free(table);
    return SQLITE_OK;
}

enum { START = 1, REVERSE = 2 };

static int plan(sqlite3_vtab *v, sqlite3_index_info *p) {
    struct trace *t = ((struct ticks *)v)->events;
    ++t->plans;
    int at[] = {-1, -1};
    int need_start = 0;
    for (int j = 0; j < p->nConstraint; ++j) {
        const struct sqlite3_index_constraint *c = p->aConstraint + j;
        if (c->op != SQLITE_INDEX_CONSTRAINT_EQ || c->iColumn < 1 || c->iColumn > 2) continue;
        if (c->iColumn == 2) need_start = 1;
        if (c->usable) at[c->iColumn - 1] = j;
    }
    if (at[0] < 0 || (need_start && at[1] < 0)) return SQLITE_CONSTRAINT;
    for (int k = 0; k < 2; ++k) {
        if (at[k] < 0) continue;
        p->aConstraintUsage[at[k]].argvIndex = k + 1;
        p->aConstraintUsage[at[k]].omit = 1;
    }
    p->idxNum = at[1] < 0 ? 0 : START;
    if (p->nOrderBy == 1 && p->aOrderBy[0].iColumn == 0) {
        p->orderByConsumed = 1;
        if (p->aOrderBy[0].desc) p->idxNum |= REVERSE;
        ++t->ordered;
    }
    p->estimatedRows = 8;
    p->estimatedCost = 8;
    p->idxStr = sqlite3_malloc(6);
    if (!p->idxStr) return SQLITE_NOMEM;
    memcpy(p->idxStr, "ticks", 6);
    p->needToFreeIdxStr = 1;
    return SQLITE_OK;
}

static int open_cursor(sqlite3_vtab *v, sqlite3_vtab_cursor **out) {
    struct trace *t = ((struct ticks *)v)->events;
    struct cursor *c = calloc(1, sizeof *c);
    if (!c) return SQLITE_NOMEM;
    ++t->opened;
    ++t->live;
    *out = &c->v;
    return SQLITE_OK;
}

static int close_cursor(sqlite3_vtab_cursor *v) {
    struct trace *t = ((struct ticks *)v->pVtab)->events;
    CHECK(t->live > 0);
    --t->live;
    ++t->closed;
    free(v);
    return SQLITE_OK;
}

static int filter(sqlite3_vtab_cursor *v, int idx, const char *name, int argc, sqlite3_value **args) {
    struct trace *t = ((struct ticks *)v->pVtab)->events;
    struct cursor *c = (struct cursor *)v;
    CHECK(name && !strcmp(name, "ticks") && argc == ((idx & START) ? 2 : 1));
    ++t->filters;
    c->count = sqlite3_value_int(args[0]);
    c->offset = argc == 2 ? sqlite3_value_int64(args[1]) : 0;
    if (argc == 2 && sqlite3_value_type(args[1]) == SQLITE_NULL) c->count = 0;
    if (c->count < 0 || c->count > 100 || c->offset > INT64_MAX - c->count) return SQLITE_RANGE;
    c->reverse = (idx & REVERSE) != 0;
    if (c->reverse) ++t->reversed;
    c->position = c->reverse ? c->count - 1 : 0;
    return SQLITE_OK;
}

static int advance(sqlite3_vtab_cursor *v) {
    struct cursor *c = (struct cursor *)v;
    c->position += c->reverse ? -1 : 1;
    return SQLITE_OK;
}

static int eof(sqlite3_vtab_cursor *v) {
    struct cursor *c = (struct cursor *)v;
    return c->position < 0 || c->position >= c->count;
}

static int column(sqlite3_vtab_cursor *v, sqlite3_context *ctx, int i) {
    struct cursor *c = (struct cursor *)v;
    CHECK(!eof(v) && i >= 0 && i <= 2);
    if (i == 0) sqlite3_result_int64(ctx, c->offset + c->position);
    if (i == 1) sqlite3_result_int(ctx, c->count);
    if (i == 2) sqlite3_result_int64(ctx, c->offset);
    return SQLITE_OK;
}

static int rowid(sqlite3_vtab_cursor *v, sqlite3_int64 *id) {
    CHECK(!eof(v));
    *id = ((struct cursor *)v)->position + 1;
    return SQLITE_OK;
}

static const sqlite3_module module = {
    .iVersion = 1, .xConnect = connect_ticks, .xBestIndex = plan, .xDisconnect = disconnect_ticks,
    .xOpen = open_cursor, .xClose = close_cursor, .xFilter = filter, .xNext = advance,
    .xEof = eof, .xColumn = column, .xRowid = rowid
};

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &s, NULL);
    if (rc) fprintf(stderr, "%s => %s\n", sql, sqlite3_errmsg(db));
    CHECK(rc == SQLITE_OK && s && sqlite3_stmt_readonly(s));
    return s;
}

static void check_plan(sqlite3 *db, struct trace *t) {
    sqlite3_stmt *s = NULL;
    const char *sql = "SELECT * FROM ticks(2)";
    CHECK(sqlite3_prepare_v3(db, sql, -1, SQLITE_PREPARE_NO_VTAB, &s, NULL) == SQLITE_ERROR && !s);
    CHECK(!t->connected && !t->plans && !t->opened);
    CHECK(sqlite3_prepare_v2(db, "SELECT * FROM ticks", -1, &s, NULL) == SQLITE_ERROR && !s);
    CHECK(t->connected && t->plans && !t->opened);
    s = prepare(db, "SELECT rowid, tick, n, start FROM ticks WHERE start=?1 AND n=?2 ORDER BY tick DESC");
    CHECK(t->ordered && !t->opened);
    const sqlite3_int64 base = INT64_C(5000000000);
    CHECK(!sqlite3_bind_int64(s, 1, base) && !sqlite3_bind_int(s, 2, 3));
    for (int i = 3; i; --i) {
        CHECK(sqlite3_step(s) == SQLITE_ROW && t->reversed);
        CHECK(sqlite3_column_int(s, 0) == i && sqlite3_column_int64(s, 1) == base + i - 1);
        CHECK(sqlite3_column_int(s, 2) == 3 && sqlite3_column_int64(s, 3) == base);
    }
    CHECK(sqlite3_step(s) == SQLITE_DONE && !t->live);
    CHECK(!sqlite3_reset(s) && !sqlite3_bind_null(s, 1) && sqlite3_step(s) == SQLITE_DONE);
    CHECK(!sqlite3_reset(s) && !sqlite3_bind_int(s, 1, 9) && !sqlite3_bind_int(s, 2, -1));
    CHECK(sqlite3_step(s) == SQLITE_RANGE && !t->live);
    CHECK(sqlite3_reset(s) == SQLITE_RANGE && !sqlite3_bind_int(s, 2, 5));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 1) == 13);
    CHECK(!sqlite3_finalize(s) && !t->live && t->filters == 4);
}

static void check_join(sqlite3 *db, struct trace *t) {
    sqlite3_stmt *s = prepare(db, "SELECT a.tick, b.tick FROM ticks(3) a JOIN ticks(a.tick,10) b"
                                  " WHERE b.tick<=11 ORDER BY a.tick, b.tick");
    const int expected[][2] = {{1,10},{2,10},{2,11}};
    for (int i = 0; i < 3; ++i) {
        CHECK(sqlite3_step(s) == SQLITE_ROW);
        CHECK(sqlite3_column_int(s, 0) == expected[i][0] && sqlite3_column_int(s, 1) == expected[i][1]);
    }
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_finalize(s) && !t->live);
}

int main(void) {
    sqlite3 *db = NULL;
    struct trace t = {0};
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!sqlite3_create_module_v2(db, "ticks", &module, &t, release));
    check_plan(db, &t);
    check_join(db, &t);
    sqlite3_stmt *s = prepare(db, "SELECT * FROM ticks(3) WHERE tick>0");
    CHECK(sqlite3_column_count(s) == 1 && !strcmp(sqlite3_column_name(s, 0), "tick"));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 1);
    CHECK(!sqlite3_close_v2(db) && !t.dropped);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 2);
    CHECK(!sqlite3_finalize(s) && t.dropped == 1);
    puts("PASS virtual table constraints, ordering, joins, error recovery and deferred close");
    return 0;
}
