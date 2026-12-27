/* A read-only eponymous table. Compile the same client against both libraries. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

enum mode { NORMAL, SECOND, VERIFY, DECLINE, LATE_ERROR, COUNT_ONLY, FILTER_ERROR, COLUMN_ERROR, OWNED_TEXT };

struct trace {
    enum mode mode;
    int advances, injected;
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

enum { START = 1, REVERSE = 2, ONLY_START = 4 };

static struct trace *events(sqlite3_vtab_cursor *c) {
    return ((struct ticks *)c->pVtab)->events;
}

static int problem(sqlite3_vtab_cursor *c, const char *message) {
    size_t bytes = strlen(message) + 1;
    CHECK(!c->pVtab->zErrMsg);
    c->pVtab->zErrMsg = sqlite3_malloc((int)bytes);
    CHECK(c->pVtab->zErrMsg);
    memcpy(c->pVtab->zErrMsg, message, bytes);
    return SQLITE_ERROR;
}

static int plan(sqlite3_vtab *v, sqlite3_index_info *p) {
    struct trace *t = ((struct ticks *)v)->events;
    ++t->plans;
    if (t->mode == DECLINE) return SQLITE_OK;
    int at[] = {-1, -1};
    int need_start = 0;
    for (int j = 0; j < p->nConstraint; ++j) {
        const struct sqlite3_index_constraint *c = p->aConstraint + j;
        if (c->op != SQLITE_INDEX_CONSTRAINT_EQ || c->iColumn < 1 || c->iColumn > 2) continue;
        if (c->iColumn == 2) need_start = 1;
        if (c->usable) at[c->iColumn - 1] = j;
    }
    if (t->mode == SECOND && at[1] >= 0 && at[0] < 0) {
        p->aConstraintUsage[at[1]].argvIndex = 1;
        p->aConstraintUsage[at[1]].omit = 1;
        p->idxNum = ONLY_START;
        p->estimatedCost = 1;
        p->estimatedRows = 1;
        return SQLITE_OK;
    }
    if (at[0] < 0 || (need_start && at[1] < 0)) return SQLITE_CONSTRAINT;
    for (int k = 0; k < 2; ++k) {
        if (at[k] < 0) continue;
        p->aConstraintUsage[at[k]].argvIndex = k + 1;
        p->aConstraintUsage[at[k]].omit = t->mode != VERIFY;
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
    ++t->filters;
    c->position = 0;
    if (t->mode == DECLINE) {
        CHECK(!idx && !name && !argc);
        c->count = 2;
        return SQLITE_OK;
    }
    if (idx == ONLY_START) {
        CHECK(argc == 1 && !name);
        c->count = sqlite3_value_type(args[0]) != SQLITE_NULL;
        c->offset = sqlite3_value_int64(args[0]);
        return SQLITE_OK;
    }
    if (t->mode == FILTER_ERROR && !t->injected++) return problem(v, "filter failed");
    CHECK(name && !strcmp(name, "ticks") && argc == ((idx & START) ? 2 : 1));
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
    ++events(v)->advances;
    if (events(v)->mode == LATE_ERROR) return problem(v, "advance failed");
    c->position += c->reverse ? -1 : 1;
    return SQLITE_OK;
}

static int eof(sqlite3_vtab_cursor *v) {
    struct cursor *c = (struct cursor *)v;
    return c->position < 0 || c->position >= c->count;
}

static int releases;

static void release_text(void *p) {
    ++releases;
    free(p);
}

static int column(sqlite3_vtab_cursor *v, sqlite3_context *ctx, int i) {
    struct cursor *c = (struct cursor *)v;
    CHECK(!eof(v) && i >= 0 && i <= 2);
    struct trace *t = events(v);
    if (t->mode == COUNT_ONLY) return problem(v, "unused column");
    if (t->mode == VERIFY && i == 1 && c->position == 1) {
        sqlite3_result_null(ctx);
        return SQLITE_OK;
    }
    if (i == 0 && (t->mode == OWNED_TEXT || (t->mode == COLUMN_ERROR && !t->injected++))) {
        char *p = malloc(4);
        CHECK(p);
        memcpy(p, "a\0b", 4);
        p[0] += c->position;
        sqlite3_result_text(ctx, p, 3, release_text);
        if (t->mode == COLUMN_ERROR) sqlite3_result_error(ctx, "column failed", -1);
        return SQLITE_OK;
    }
    if (i == 0) sqlite3_result_int64(ctx, c->offset + c->position);
    if (i == 1) sqlite3_result_int(ctx, c->count);
    if (i == 2) sqlite3_result_int64(ctx, c->offset);
    return SQLITE_OK;
}

static int rowid(sqlite3_vtab_cursor *v, sqlite3_int64 *id) {
    CHECK(!eof(v));
    if (events(v)->mode == COUNT_ONLY) return problem(v, "unused rowid");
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

static void expect(sqlite3_stmt *s, int value) {
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 0) == SQLITE_INTEGER);
    CHECK(sqlite3_column_int(s, 0) == value);
}

static void done(sqlite3_stmt *s, struct trace *t) {
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_finalize(s));
    CHECK(!t->live && t->opened == t->closed);
}

static void constraints(sqlite3 *db, struct trace *t) {
    t->mode = VERIFY;
    const char *sql[] = {"SELECT tick FROM ticks('03')", "SELECT tick FROM ticks WHERE n=3"};
    for (int i = 0; i < 2; ++i) {
        sqlite3_stmt *s = prepare(db, sql[i]);
        expect(s, 0);
        expect(s, 2);
        done(s, t);
    }
    t->mode = SECOND;
    sqlite3_stmt *s = prepare(db, "SELECT b.tick FROM ticks(2) a CROSS JOIN ticks b WHERE b.start=a.tick ORDER BY 1");
    expect(s, 0);
    expect(s, 1);
    done(s, t);
    t->mode = DECLINE;
    int before = t->filters;
    s = prepare(db, "SELECT tick FROM ticks WHERE n IN (1,2) ORDER BY tick");
    expect(s, 0);
    expect(s, 1);
    done(s, t);
    CHECK(t->filters == before + 1);
    done(prepare(db, "SELECT tick FROM ticks WHERE 0"), t);
    CHECK(t->filters == before + 1);
}

static void cursor_steps(sqlite3 *db, struct trace *t) {
    t->mode = COUNT_ONLY;
    sqlite3_stmt *s = prepare(db, "SELECT count(*) FROM ticks(3)");
    expect(s, 3);
    done(s, t);

    t->mode = LATE_ERROR;
    int start = t->advances;
    s = prepare(db, "SELECT tick FROM ticks(3) LIMIT 1");
    expect(s, 0);
    done(s, t);
    CHECK(t->advances == start);
    s = prepare(db, "SELECT tick FROM ticks(3)");
    expect(s, 0);
    CHECK(t->live == 1 && t->advances == start);
    CHECK(sqlite3_step(s) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "advance failed"));
    CHECK(sqlite3_reset(s) == SQLITE_ERROR && !t->live);
    expect(s, 0);
    CHECK(!sqlite3_reset(s) && !t->live && t->advances == start + 1);
    CHECK(!sqlite3_finalize(s));

    for (int i = 0; i < 2; ++i) {
        t->mode = i ? COLUMN_ERROR : FILTER_ERROR;
        t->injected = 0;
        s = prepare(db, "SELECT tick FROM ticks(1)");
        CHECK(sqlite3_step(s) == SQLITE_ERROR);
        CHECK(!strcmp(sqlite3_errmsg(db), i ? "column failed" : "filter failed"));
        CHECK(sqlite3_reset(s) == SQLITE_ERROR && !t->live);
        expect(s, 0);
        done(s, t);
        CHECK(releases == i);
    }
}

static void simultaneous(sqlite3 *db, struct trace *t) {
    t->mode = OWNED_TEXT;
    sqlite3_stmt *a = prepare(db, "SELECT rowid,tick,n FROM ticks(3)");
    sqlite3_stmt *b = prepare(db, "SELECT tick FROM ticks(2)");
    int first = releases;
    expect(a, 1);
    const unsigned char *text = sqlite3_column_text(a, 1);
    CHECK(text && sqlite3_column_bytes(a, 1) == 3);
    CHECK(sqlite3_step(b) == SQLITE_ROW && t->live == 2);
    CHECK(!sqlite3_finalize(b) && t->live == 1 && !memcmp(text, "a\0b", 3));
    for (int i = 2; i <= 3; ++i) {
        expect(a, i);
        text = sqlite3_column_text(a, 1);
        CHECK(text && text[0] == 'a' + i - 1 && text[1] == 0 && text[2] == 'b');
        CHECK(sqlite3_column_bytes(a, 1) == 3 && sqlite3_column_int(a, 2) == 3);
    }
    done(a, t);
    CHECK(releases == first + 4);
}

int main(void) {
    sqlite3 *db = NULL;
    struct trace t = {0};
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!sqlite3_create_module_v2(db, "ticks", &module, &t, release));
    check_plan(db, &t);
    check_join(db, &t);
    constraints(db, &t);
    cursor_steps(db, &t);
    simultaneous(db, &t);
    t.mode = NORMAL;
    sqlite3_stmt *s = prepare(db, "SELECT * FROM ticks(3) WHERE tick>0");
    CHECK(sqlite3_column_count(s) == 1 && !strcmp(sqlite3_column_name(s, 0), "tick"));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 1);
    CHECK(!sqlite3_close_v2(db) && !t.dropped);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 2);
    CHECK(!sqlite3_finalize(s) && t.dropped == 1);
    puts("PASS virtual table constraints, ordering, joins, error recovery and deferred close");
    return 0;
}
