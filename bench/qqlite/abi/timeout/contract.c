// SPDX-License-Identifier: Apache-2.0
#include <sqlite3.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(test) do { \
    if (!(test)) { \
        fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #test); \
        exit(EXIT_FAILURE); \
    } \
} while (0)

static void expect_timeout(sqlite3 *db, const char *sql, int expected) {
    sqlite3_stmt *stmt = NULL;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK && stmt);
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_INTEGER);
    CHECK(sqlite3_column_int(stmt, 0) == expected);
    CHECK(sqlite3_step(stmt) == SQLITE_DONE && sqlite3_finalize(stmt) == SQLITE_OK);
}

static void settings(sqlite3 *db, sqlite3 *other) {
    const char *pragma = "PRAGMA busy_timeout";
    const char *table = "SELECT timeout FROM pragma_busy_timeout";
    expect_timeout(db, pragma, 0);
    expect_timeout(other, table, 0);
    CHECK(sqlite3_busy_timeout(other, 41) == SQLITE_OK);
    expect_timeout(db, pragma, 0);

    const int requests[] = {12, INT_MAX, -1, 19, 0, INT_MIN};
    for (size_t i = 0; i < sizeof requests / sizeof *requests; ++i) {
        int expected = requests[i] > 0 ? requests[i] : 0;
        CHECK(sqlite3_busy_timeout(db, requests[i]) == SQLITE_OK);
        expect_timeout(db, pragma, expected);
        expect_timeout(db, table, expected);
        expect_timeout(other, pragma, 41);
    }

    expect_timeout(db, "PRAGMA busy_timeout=321", 321);
    expect_timeout(db, table, 321);
    CHECK(sqlite3_busy_timeout(db, 0) == SQLITE_OK);
    expect_timeout(db, pragma, 0);
    expect_timeout(other, table, 41);
}

static void diagnostic(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    CHECK(sqlite3_prepare_v2(db, "SELECT missing_timeout_name", -1, &stmt, NULL) == SQLITE_ERROR && !stmt);
    const char *message = sqlite3_errmsg(db);
    char saved[128];
    CHECK(message && strlen(message) < sizeof saved);
    memcpy(saved, message, strlen(message) + 1);
    int extended = sqlite3_extended_errcode(db);
    int offset = sqlite3_error_offset(db);
    CHECK(extended == SQLITE_ERROR && offset == 7);

    CHECK(sqlite3_busy_timeout(db, 123) == SQLITE_OK);
    CHECK(sqlite3_errcode(db) == SQLITE_ERROR && sqlite3_extended_errcode(db) == extended);
    CHECK(sqlite3_error_offset(db) == offset && !strcmp(sqlite3_errmsg(db), saved));
    expect_timeout(db, "PRAGMA busy_timeout", 123);
}

int main(void) {
    sqlite3 *db = NULL, *other = NULL;
    CHECK(sqlite3_open(":memory:", &db) == SQLITE_OK && db);
    CHECK(sqlite3_open(":memory:", &other) == SQLITE_OK && other);
    settings(db, other);
    diagnostic(db);
    CHECK(sqlite3_close(other) == SQLITE_OK && sqlite3_close(db) == SQLITE_OK);
    puts("PASS busy timeout settings, limits and retained diagnostics");
    return 0;
}
