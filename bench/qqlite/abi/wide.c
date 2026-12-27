/* Run this client against each provider using the same SQLite header. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

_Static_assert(sizeof(uint_least16_t) == 2, "UTF-16 code units must be two bytes");

static void scalar(sqlite3_context *ctx, int n, sqlite3_value **args) {
    int *count = sqlite3_user_data(ctx);
    CHECK(count && n == 1 && sqlite3_value_int(args[0]) == 17);
    ++*count;
    sqlite3_result_int(ctx, 19);
}

static int compare(void *data, int na, const void *a, int nb, const void *b) {
    int *count = data;
    CHECK(count && na == 4 && nb == 2 && !memcmp(a, u"\U0001f600", 4) && !memcmp(b, u"\u6c34", 2));
    ++*count;
    return na - nb;
}

static void check_registration(sqlite3 *db) {
    int calls = 0, compares = 0;
    const uint_least16_t *name = u"f\u6c34", *order = u"cmp\U0001f600";
    CHECK(!sqlite3_create_function16(db, name, 1, SQLITE_UTF8, &calls, scalar, NULL, NULL));
    CHECK(!sqlite3_create_collation16(db, order, SQLITE_UTF16, &compares, compare));
    sqlite3_stmt *stmt = NULL;
    const uint_least16_t *sql = u"SELECT f\u6c34(17), '\U0001f600' COLLATE cmp\U0001f600 > '\u6c34'";
    CHECK(!sqlite3_prepare16_v2(db, sql, -1, &stmt, NULL));
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && calls == 1 && compares == 1);
    CHECK(sqlite3_column_int(stmt, 0) == 19 && sqlite3_column_int(stmt, 1) == 1);
    CHECK(!sqlite3_finalize(stmt));
    CHECK(!sqlite3_create_function16(db, name, 1, SQLITE_UTF8, NULL, NULL, NULL, NULL));
    CHECK(!sqlite3_create_collation16(db, order, SQLITE_UTF16, NULL, NULL));

    uint_least16_t boundary[87] = {0};
    for (int i = 0; i < 85; ++i) boundary[i] = 0x6c34;
    CHECK(!sqlite3_create_function16(db, boundary, 1, SQLITE_UTF8, NULL, NULL, NULL, NULL));
    boundary[85] = 'x';
    CHECK(sqlite3_create_function16(db, boundary, 1, SQLITE_UTF8, NULL, NULL, NULL, NULL) == SQLITE_MISUSE);
}

static void check_prepare(sqlite3 *db) {
    const uint_least16_t sql[] = u"SELECT '\u6c34;\U0001f600'; SELECT 2";
    const char utf8[] = "\xe6\xb0\xb4;\xf0\x9f\x98\x80";
    const void *tail = NULL;
    sqlite3_stmt *stmt = NULL;
    CHECK(!sqlite3_prepare16_v3(db, sql, -1, SQLITE_PREPARE_PERSISTENT, &stmt, &tail));
    CHECK(stmt && tail == sql + sizeof(u"SELECT '\u6c34;\U0001f600';") / 2 - 1);
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && !strcmp((const char *)sqlite3_column_text(stmt, 0), utf8));
    CHECK(!sqlite3_finalize(stmt));
    CHECK(!sqlite3_prepare16_v2(db, tail, -1, &stmt, &tail));
    CHECK(stmt && tail == sql + sizeof sql / 2 - 1);
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_int(stmt, 0) == 2 && !sqlite3_finalize(stmt));

    const uint_least16_t bounded[] = {'S','E','L','E','C','T',' ','1','2'};
    CHECK(!sqlite3_prepare16_v2(db, bounded, sizeof bounded - 2, &stmt, &tail));
    CHECK(stmt && tail == bounded + 8 && !strcmp(sqlite3_sql(stmt), "SELECT 1"));
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_int(stmt, 0) == 1 && !sqlite3_finalize(stmt));
    CHECK(!sqlite3_prepare16_v3(db, bounded, sizeof bounded, 0, &stmt, &tail));
    CHECK(stmt && tail == bounded + 9 && !strcmp(sqlite3_sql(stmt), "SELECT 12"));
    CHECK(!sqlite3_finalize(stmt));
    CHECK(!sqlite3_prepare16_v2(db, bounded, 0, &stmt, &tail) && !stmt && tail == bounded);

    CHECK(sqlite3_prepare16_v2(db, bounded, 14, &stmt, &tail) == SQLITE_ERROR && !stmt && tail == bounded + 7);
    const uint_least16_t vtab[] = u"SELECT * FROM json_each('[1]')";
    CHECK(sqlite3_prepare16_v3(db, vtab, -1, SQLITE_PREPARE_NO_VTAB, &stmt, &tail) == SQLITE_ERROR);
    CHECK(!stmt && tail == vtab + sizeof vtab / 2 - 1);

    const uint_least16_t embedded[] = u"SELECT 3\0SELECT 4";
    CHECK(!sqlite3_prepare16_v2(db, embedded, sizeof embedded, &stmt, &tail));
    CHECK(stmt && tail == embedded + 8 && !strcmp(sqlite3_sql(stmt), "SELECT 3") && !sqlite3_finalize(stmt));
    const uint_least16_t empty[] = u"-- \U0001f600";
    CHECK(!sqlite3_prepare16_v2(db, empty, -1, &stmt, &tail) && !stmt && tail == empty + 5);
}

static void check_bom(sqlite3 *db) {
    const uint_least16_t sql[] = u"\ufeffSELECT '\U0001f600'; SELECT 3";
    const void *tail = NULL;
    sqlite3_stmt *stmt = NULL;
    CHECK(!sqlite3_prepare16_v2(db, sql, -1, &stmt, &tail));
    /* SQLite 3.55 counts UTF-8 scalars against the original, native-order buffer including the mark. */
    CHECK(stmt && tail == sql + 12 && !strcmp(sqlite3_sql(stmt), "SELECT '\xf0\x9f\x98\x80';"));
    CHECK(!sqlite3_finalize(stmt));
    const unsigned char *bytes = (const unsigned char *)sql;
    unsigned char swapped[sizeof sql];
    for (size_t i = 0; i < sizeof sql; ++i) swapped[i] = bytes[i ^ 1];
    CHECK(!sqlite3_prepare16_v3(db, swapped, sizeof swapped, 0, &stmt, &tail));
    CHECK(stmt && tail == swapped + 22 && !strcmp(sqlite3_sql(stmt), "SELECT '\xf0\x9f\x98\x80';"));
    CHECK(!sqlite3_finalize(stmt));
    CHECK(!sqlite3_prepare16_v2(db, sql, 2, &stmt, &tail) && !stmt && tail == sql);
}

int main(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open16(u":memory:", &db) && db);
    check_prepare(db);
    check_bom(db);
    check_registration(db);
    CHECK(!sqlite3_close(db));
    puts("PASS UTF-16 open, statement tails and callback names");
    return 0;
}
