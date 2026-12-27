/* Compare FTS5 column text and counts through the public callback API. */
#include <sqlite3.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { WIDTH = 4 };
static sqlite3 *db;
static const char *current;

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s line %d: %s (%s)\n", current, __LINE__, #x, db ? sqlite3_errmsg(db) : "open"); \
    exit(1); \
} } while (0)

typedef struct {
    const char *text;
    int bytes, tokens;
} Field;

typedef struct {
    sqlite3_int64 rowid;
    Field fields[WIDTH];
} Document;

#define TEXT(t, n) {t, sizeof(t) - 1, n}
static const Document docs[] = {
    {3, {TEXT("red red blue", 3), TEXT("label alpha", 0), {0}, TEXT("", 0)}},
    {7, {TEXT("red\0green", 2), {0}, TEXT("h\xc3\xa9 red", 2), TEXT("road caf\xc3\xa9 caf\xc3\xa9", 3)}},
    {8, {TEXT("blue", 1), TEXT("red red red", 0), TEXT("yellow", 1), TEXT("green green", 2)}},
};

typedef struct {
    const char *name, *options;
    bool contentless, no_sizes;
} Profile;

static const Profile profiles[] = {
    {"content full", "", false, false},
    {"content column without docsize", ",detail=column,columnsize=0", false, true},
    {"contentless column without docsize", ",content='',detail=column,columnsize=0", true, true},
    {"contentless none with docsize", ",content='',detail=none", true, false},
    {"contentless full without docsize", ",content='',columnsize=0", true, true},
};

static sqlite3_stmt *prepare(const char *sql) {
    sqlite3_stmt *s = NULL;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK);
    return s;
}

static void finish(sqlite3_stmt *s) {
    CHECK(sqlite3_step(s) == SQLITE_DONE);
    CHECK(sqlite3_finalize(s) == SQLITE_OK);
}

static void read_fields(const Fts5ExtensionApi *api, Fts5Context *fts, sqlite3_context *out,
                        int argc, sqlite3_value **argv) {
    (void)argv;
    const Profile *p = api->xUserData(fts);
    CHECK(p && argc == 0 && api->xColumnCount(fts) == WIDTH);
    sqlite3_int64 rowid = api->xRowid(fts), row_count = -1;
    const Document *d = rowid == docs[0].rowid ? docs : docs + 1;
    CHECK(rowid == d->rowid);
    CHECK(api->xRowCount(fts, &row_count) == SQLITE_OK);
    CHECK(row_count == (sqlite3_int64)(sizeof docs / sizeof *docs));

    const char *text[WIDTH];
    int bytes[WIDTH];
    for (int i = 0; i < WIDTH; ++i) {
        CHECK(api->xColumnText(fts, i, &text[i], &bytes[i]) == SQLITE_OK);
    }

    int sizes = 0;
    sqlite3_int64 totals = 0;
    printf("row %lld", (long long)rowid);
    for (int i = 0; i < WIDTH; ++i) {
        int n = -99;
        sqlite3_int64 total = -99, want = 0;
        for (size_t j = 0; j < sizeof docs / sizeof *docs; ++j) want += docs[j].fields[i].tokens;
        int size = p->contentless && p->no_sizes && i != 1 ? -1 : d->fields[i].tokens;
        CHECK(api->xColumnSize(fts, i, &n) == SQLITE_OK);
        CHECK(api->xColumnTotalSize(fts, i, &total) == SQLITE_OK);
        printf(" [%d/%lld]", n, (long long)total);
        CHECK(n == size && total == want);
        sizes += n;
        totals += total;
    }

    int n = -99;
    sqlite3_int64 total = -99;
    CHECK(api->xColumnSize(fts, -5, &n) == SQLITE_OK && n == sizes);
    CHECK(api->xColumnTotalSize(fts, -5, &total) == SQLITE_OK && total == totals);
    printf(" sum %d/%lld", n, (long long)total);
    CHECK(api->xColumnSize(fts, WIDTH, &n) == SQLITE_RANGE);
    CHECK(api->xColumnTotalSize(fts, WIDTH, &total) == SQLITE_RANGE);
    const char *invalid;
    CHECK(api->xColumnText(fts, -1, &invalid, &n) == SQLITE_RANGE);
    CHECK(api->xColumnText(fts, WIDTH, &invalid, &n) == SQLITE_RANGE);

    /* Earlier text remains readable while the callback visits other columns. */
    for (int i = 0; i < WIDTH; ++i) {
        if (p->contentless || !d->fields[i].text) {
            CHECK(!text[i] && bytes[i] == 0);
            printf(" -");
        } else {
            CHECK(text[i] && bytes[i] == d->fields[i].bytes);
            CHECK(!memcmp(text[i], d->fields[i].text, (size_t)bytes[i]));
            printf(" ");
            for (int j = 0; j < bytes[i]; ++j) printf("%02x", (unsigned char)text[i][j]);
            if (!bytes[i]) printf("empty");
        }
    }
    puts("");
    sqlite3_result_int64(out, rowid);
}

static void run(const Profile *p) {
    db = NULL;
    current = p->name;
    puts(current);
    CHECK(sqlite3_open(":memory:", &db) == SQLITE_OK);
    fts5_api *api = NULL;
    sqlite3_stmt *s = prepare("SELECT fts5(?1)");
    CHECK(sqlite3_bind_pointer(s, 1, &api, "fts5_api_ptr", NULL) == SQLITE_OK);
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    finish(s);
    CHECK(api && api->xCreateFunction(api, "read_fields", (void *)p, read_fields, NULL) == SQLITE_OK);

    char sql[128];
    int n = snprintf(sql, sizeof sql, "CREATE VIRTUAL TABLE t USING fts5(a,b UNINDEXED,c,d%s)", p->options);
    CHECK(n > 0 && n < (int)sizeof sql);
    finish(prepare(sql));
    s = prepare("INSERT INTO t(rowid,a,b,c,d) VALUES(?1,?2,?3,?4,?5)");
    for (size_t j = 0; j < sizeof docs / sizeof *docs; ++j) {
        CHECK(sqlite3_bind_int64(s, 1, docs[j].rowid) == SQLITE_OK);
        for (int i = 0; i < WIDTH; ++i) {
            Field field = docs[j].fields[i];
            CHECK(sqlite3_bind_text(s, i + 2, field.text, field.bytes, SQLITE_STATIC) == SQLITE_OK);
        }
        CHECK(sqlite3_step(s) == SQLITE_DONE && sqlite3_reset(s) == SQLITE_OK);
    }
    CHECK(sqlite3_finalize(s) == SQLITE_OK);
    s = prepare("SELECT rowid,read_fields(t) FROM t('red') ORDER BY rowid");
    for (int i = 0; i < 2; ++i) {
        CHECK(sqlite3_step(s) == SQLITE_ROW);
        CHECK(sqlite3_column_int64(s, 0) == docs[i].rowid && sqlite3_column_int64(s, 1) == docs[i].rowid);
    }
    finish(s);
    CHECK(sqlite3_close(db) == SQLITE_OK);
}

int main(void) {
    for (size_t i = 0; i < sizeof profiles / sizeof *profiles; ++i) run(profiles + i);
    return 0;
}
