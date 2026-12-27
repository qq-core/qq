/* A result table can outlive the connection, a later query or its error message. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

static char **query(sqlite3 *db, const char *sql, int rows, int columns) {
    char *error = NULL, **result = NULL;
    int n = -1, m = -1;
    int rc = sqlite3_get_table(db, sql, &result, &n, &m, &error);
    if (rc) fprintf(stderr, "query failed %d %s\n", rc, error ? error : "");
    CHECK(!rc && !error && result && n == rows && m == columns);
    return result;
}

static void failure(sqlite3 *db, const char *sql, const char *message) {
    char **out = NULL;
    char *error = NULL;
    int rows = -1, cols = -1;
    CHECK(sqlite3_get_table(db, sql, &out, &rows, &cols, &error) == SQLITE_ERROR);
    CHECK(!out && !rows && !cols && error && error[0]);
    CHECK(!message || !strcmp(error, message));
    sqlite3_free(error);
    CHECK(sqlite3_get_table(db, sql, &out, &rows, &cols, NULL) == SQLITE_ERROR);
    CHECK(!out && !rows && !cols);
}

static void diagnostics(sqlite3 *db) {
    char detail[] = "duplicate \xe6\xb0\xb4";
    const uint_least16_t wide[] = u"duplicate \u6c34";
    CHECK(!sqlite3_set_errmsg(db, SQLITE_CONSTRAINT_UNIQUE, detail));
    detail[0] = 'D';
    CHECK(sqlite3_errcode(db) == SQLITE_CONSTRAINT && sqlite3_extended_errcode(db) == SQLITE_CONSTRAINT_UNIQUE);
    CHECK(!strcmp(sqlite3_errmsg(db), "duplicate \xe6\xb0\xb4"));
    CHECK(!memcmp(sqlite3_errmsg16(db), wide, sizeof wide));
    CHECK(!sqlite3_extended_result_codes(db, 1));
    CHECK(sqlite3_errcode(db) == SQLITE_CONSTRAINT_UNIQUE);
    CHECK(!sqlite3_set_errmsg(db, SQLITE_BUSY, NULL));
    CHECK(!strcmp(sqlite3_errmsg(db), sqlite3_errstr(SQLITE_BUSY)));
    CHECK(!sqlite3_set_errmsg(db, SQLITE_ERROR, "") && !*sqlite3_errmsg(db));
    CHECK(!sqlite3_set_errmsg(db, SQLITE_OK, "ignored"));
    CHECK(!sqlite3_errcode(db) && !strcmp(sqlite3_errmsg(db), sqlite3_errstr(SQLITE_OK)));
    CHECK(!sqlite3_extended_result_codes(db, 0));
}

int main(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open(":memory:", &db));
    diagnostics(db);
    sqlite3_free_table(NULL);
    sqlite3_free_table(query(db, "CREATE TABLE t(i)", 0, 0));
    sqlite3_free_table(query(db, "SELECT i FROM t", 0, 0));
    char **first = query(db, "SELECT 1 WHERE 0; SELECT NULL AS n, '' AS e, x'41' AS b;"
                            "INSERT INTO t VALUES(47); SELECT i, 'water', 2.5 FROM t; SELECT 2 WHERE 0", 2, 3);
    CHECK(!strcmp(first[0], "n") && !strcmp(first[1], "e") && !strcmp(first[2], "b"));
    CHECK(!first[3] && first[4] && !first[4][0] && !strcmp(first[5], "A"));
    CHECK(!strcmp(first[6], "47") && !strcmp(first[7], "water") && !strcmp(first[8], "2.5"));
    failure(db, "SELECT i FROM t; SELECT 2, 3", "sqlite3_get_table() called with two or more incompatible queries");
    failure(db, "SELECT i FROM t; SELECT a FROM missing", NULL);
    const char *sql = "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM r WHERE i<300) "
                      "SELECT i AS k,printf('%04d',i) AS val FROM r ORDER BY i";
    char **large = query(db, sql, 300, 2);
    CHECK(!sqlite3_close(db));
    CHECK(!strcmp(large[0], "k") && !strcmp(large[1], "val"));
    for (int i = 1; i <= 300; ++i) {
        char number[12], padded[12];
        snprintf(number, sizeof number, "%d", i);
        snprintf(padded, sizeof padded, "%04d", i);
        CHECK(!strcmp(large[2 * i], number) && !strcmp(large[2 * i + 1], padded));
    }
    sqlite3_free_table(large);
    CHECK(!first[3] && !strcmp(first[6], "47") && !strcmp(first[7], "water"));
    sqlite3_free_table(first);
    puts("PASS result tables, first nonempty headings, errors, NULLs and ownership after close");
    return 0;
}
