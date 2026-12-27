/* Run against SQLite 3.55 and the provider. An unrelated index cannot determine
 * the ordering or equivalence classes of an application-defined collation. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures;

#define REQUIRE(expr) do { if (!(expr)) { \
    fprintf(stderr, "line %d failed %s\n", __LINE__, #expr); exit(1); \
} } while (0)

struct ordering {
    int direction;
    int calls;
    int drops;
};

static int width(void *data, int na, const void *a, int nb, const void *b) {
    struct ordering *o = data;
    REQUIRE(!o->drops && (!na || a) && (!nb || b));
    ++o->calls;
    return o->direction * ((na > nb) - (na < nb));
}

static void drop(void *data) {
    struct ordering *o = data;
    REQUIRE(++o->drops == 1);
}

static void exec(sqlite3 *db, const char *sql) {
    int rc = sqlite3_exec(db, sql, NULL, NULL, NULL);
    if (rc) fprintf(stderr, "%s returned %d %s\n", sql, rc, sqlite3_errmsg(db));
    REQUIRE(rc == SQLITE_OK);
}

/* Each expected row consists of a single digit. Check type as well as value. */
static void result(sqlite3 *db, const char *sql, const char *digits) {
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &s, NULL);
    if (rc) {
        fprintf(stderr, "%s returned %d %s\n", sql, rc, sqlite3_errmsg(db));
        ++failures;
        return;
    }
    REQUIRE(s && sqlite3_column_count(s) == 1);
    int ok = 1;
    size_t n = 0;
    char rows[32] = {0};
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        REQUIRE(n + 1 < sizeof rows);
        sqlite3_int64 x = sqlite3_column_int64(s, 0);
        ok &= sqlite3_column_type(s, 0) == SQLITE_INTEGER && x >= 0 && x <= 9;
        rows[n++] = ok ? (char)('0' + x) : '?';
    }
    if (rc != SQLITE_DONE || !ok || strcmp(rows, digits)) {
        fprintf(stderr, "%s expected [%s], got [%s] rc %d %s\n", sql, digits, rows, rc, sqlite3_errmsg(db));
        ++failures;
    }
    REQUIRE(sqlite3_finalize(s) == (rc == SQLITE_DONE ? SQLITE_OK : rc));
}

static void run(sqlite3 *db) {
    result(db, "SELECT id FROM k WHERE s COLLATE width='xx' ORDER BY id", "13");
    result(db, "SELECT id FROM k WHERE 'xx'=s COLLATE width ORDER BY id", "13");
    result(db, "SELECT id FROM k WHERE s COLLATE width BETWEEN 'xx' AND 'xxx' ORDER BY id", "1357");
    result(db, "SELECT id FROM k WHERE s COLLATE width IN ('?', 'xxx', 'y') ORDER BY id", "2457");
    result(db, "SELECT id FROM k WHERE s COLLATE width IN (SELECT s FROM k WHERE id=2) ORDER BY id", "24");
    result(db, "SELECT id FROM k ORDER BY s COLLATE WiDtH, id", "68241357");
    result(db, "SELECT id FROM k ORDER BY s COLLATE width DESC, id LIMIT 4", "5713");
    result(db, "SELECT count(DISTINCT s COLLATE width) FROM k", "4");
    result(db, "SELECT count(*) FROM k WHERE s IS NOT NULL GROUP BY s COLLATE width ORDER BY s COLLATE width", "1222");
    result(db, "SELECT length(CAST(max(s COLLATE width) AS BLOB)) FROM k", "3");
    result(db, "SELECT a.id FROM k a JOIN k b ON a.s COLLATE width=b.s WHERE b.id=3 ORDER BY a.id", "13");
    result(db, "SELECT id FROM k WHERE s='by' ORDER BY id", "3");
    result(db, "SELECT id FROM k WHERE s COLLATE binary='by' ORDER BY id", "");
}

int main(void) {
    sqlite3 *db = NULL;
    struct ordering forward = {1, 0, 0}, reverse = {-1, 0, 0};
    REQUIRE(!sqlite3_open(":memory:", &db));
    REQUIRE(!sqlite3_create_collation_v2(db, "width", SQLITE_UTF8, &forward, width, drop));
    exec(db, "CREATE TABLE k(id INTEGER PRIMARY KEY,s TEXT COLLATE nocase)");
    exec(db, "INSERT INTO k VALUES (1,'aa'),(2,'z'),(3,'BY'),(4,'q'),(5,'aaA'),(6,NULL),(7,CAST(x'610062' AS TEXT)),"
             "(8,'')");
    run(db);
    REQUIRE(forward.calls && !forward.drops);
    exec(db, "CREATE INDEX kn ON k(s)");
    exec(db, "CREATE INDEX kb ON k(s COLLATE binary DESC)");
    run(db);

    sqlite3_stmt *s = NULL;
    const char *sql = "SELECT id FROM k WHERE s IS NOT NULL ORDER BY s COLLATE width,id LIMIT 1";
    REQUIRE(!sqlite3_prepare_v2(db, sql, -1, &s, NULL));
    REQUIRE(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 8);
    int rc = sqlite3_create_collation_v2(db, "WIDTH", SQLITE_UTF8, &reverse, width, drop);
    REQUIRE(rc == SQLITE_BUSY && !reverse.drops && !forward.drops);
    REQUIRE(!sqlite3_reset(s));
    REQUIRE(!sqlite3_create_collation_v2(db, "WIDTH", SQLITE_UTF8, &reverse, width, drop));
    REQUIRE(forward.drops == 1 && !reverse.drops);
    REQUIRE(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 5);
    REQUIRE(reverse.calls && !sqlite3_finalize(s));
    REQUIRE(!sqlite3_close(db) && reverse.drops == 1);
    if (failures) return 1;
    puts("PASS collation comparisons, grouping, joins and ordering before and after index creation");
    return 0;
}
