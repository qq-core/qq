/* SPDX-License-Identifier: Apache-2.0 */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct change {
    const char *label, *setup, *query, *cookie, *change;
    int columns;
    const char *before[2], *after[2];
    sqlite3_int64 values[2];
};

static int schema_cookie(sqlite3 *db, const char *sql, int *value) {
    sqlite3_stmt *stmt = NULL;
    int ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_ROW;
    if (ok) {
        *value = sqlite3_column_int(stmt, 0);
        ok = sqlite3_step(stmt) == SQLITE_DONE;
    }
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static int names(sqlite3_stmt *stmt, const struct change *test, const char *phase,
                 const char *const expected[2]) {
    int count = sqlite3_column_count(stmt);
    if (count != test->columns) {
        fprintf(stderr, "%s %s: expected %d columns, got %d\n", test->label, phase, test->columns, count);
        return 0;
    }
    int ok = 1;
    for (int i = 0; i < count; ++i) {
        const char *actual = sqlite3_column_name(stmt, i);
        if (!actual || strcmp(expected[i], actual)) {
            fprintf(stderr, "%s %s: column %d expected %s, got %s\n",
                test->label, phase, i, expected[i], actual ? actual : "(null)");
            ok = 0;
        }
    }
    return ok;
}

static int run(const struct change *test) {
    sqlite3 *db = NULL;
    sqlite3_stmt *stmt = NULL;
    int before, after, ok = 0;
#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s: %s (%s)\n", test->label, #x, sqlite3_errmsg(db)); \
    goto cleanup; \
} } while (0)
    CHECK(sqlite3_open(":memory:", &db) == SQLITE_OK);
    CHECK(sqlite3_exec(db, test->setup, NULL, NULL, NULL) == SQLITE_OK);
    CHECK(sqlite3_prepare_v2(db, test->query, -1, &stmt, NULL) == SQLITE_OK && stmt);
    if (!names(stmt, test, "at prepare", test->before)) goto cleanup;
    CHECK(schema_cookie(db, test->cookie, &before));
    CHECK(sqlite3_exec(db, test->change, NULL, NULL, NULL) == SQLITE_OK);
    CHECK(schema_cookie(db, test->cookie, &after));
    CHECK(before == after);
    if (!names(stmt, test, "before step", test->before)) goto cleanup;
    CHECK(sqlite3_step(stmt) == SQLITE_ROW);
    int names_ok = names(stmt, test, "at row", test->after);
    CHECK(sqlite3_data_count(stmt) == test->columns);
    for (int i = 0; i < test->columns; ++i) {
        CHECK(sqlite3_column_type(stmt, i) == SQLITE_INTEGER);
        CHECK(sqlite3_column_int64(stmt, i) == test->values[i]);
    }
    CHECK(sqlite3_step(stmt) == SQLITE_DONE);
    ok = names_ok;
cleanup:
    if (sqlite3_finalize(stmt) != SQLITE_OK) ok = 0;
    if (sqlite3_close(db) != SQLITE_OK) ok = 0;
    return ok;
#undef CHECK
}

int main(void) {
    const struct change tests[] = {
        {
            "rollback and add",
            "CREATE TABLE t(a);INSERT INTO t VALUES(3);BEGIN;"
                "ALTER TABLE t ADD COLUMN first INTEGER DEFAULT 11",
            "SELECT * FROM t", "PRAGMA main.schema_version",
            "ROLLBACK;BEGIN; \tALTER TABLE t ADD COLUMN second INTEGER DEFAULT 12345",
            2, {"a", "first"}, {"a", "second"}, {3, 12345}
        },
        {
            "reattach",
            "ATTACH ':memory:' AS aux;CREATE TABLE aux.t(first);INSERT INTO aux.t VALUES(1)",
            "SELECT * FROM aux.t", "PRAGMA aux.schema_version",
            "DETACH aux;ATTACH ':memory:' AS aux;CREATE TABLE aux.t(second);INSERT INTO aux.t VALUES(2)",
            1, {"first"}, {"second"}, {2}
        },
        {
            "column name settings",
            "CREATE TABLE t(a);INSERT INTO t VALUES(3)",
            "SELECT a FROM t", "PRAGMA main.schema_version",
            "PRAGMA short_column_names=OFF;PRAGMA full_column_names=ON",
            1, {"a"}, {"t.a"}, {3}
        },
        {
            "ordinary update",
            "CREATE TABLE t(a);INSERT INTO t VALUES(3)",
            "SELECT * FROM t", "PRAGMA main.schema_version",
            "UPDATE t SET a=4",
            1, {"a"}, {"a"}, {4}
        },
    };
    int ok = 1;
    for (size_t i = 0; i < sizeof tests / sizeof *tests; ++i) {
        if (!run(&tests[i])) ok = 0;
    }
    if (!ok) return EXIT_FAILURE;
    puts("PASS prepared names refresh on the first step with an unchanged schema cookie");
    return EXIT_SUCCESS;
}
