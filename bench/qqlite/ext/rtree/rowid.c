#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "line %d %s failed\n", __LINE__, #x); exit(1); \
} } while (0)

static void exec(sqlite3 *db, const char *sql) {
    CHECK(sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK);
}

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = NULL;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK);
    return stmt;
}

static void check_rows(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = prepare(db, sql);
    CHECK(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_int(stmt, 0) == 1);
    CHECK(sqlite3_step(stmt) == SQLITE_DONE);
    CHECK(sqlite3_finalize(stmt) == SQLITE_OK);
}

static void mismatch(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = prepare(db, sql);
    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_MISMATCH) {
        fprintf(stderr, "step returned %d (%s) for %s\n", rc, sqlite3_errmsg(db), sql);
    }
    CHECK(rc == SQLITE_MISMATCH);
    CHECK(sqlite3_errcode(db) == SQLITE_MISMATCH);
    CHECK(sqlite3_extended_errcode(db) == SQLITE_MISMATCH);
    CHECK(strcmp(sqlite3_errmsg(db), "datatype mismatch") == 0);
    CHECK(sqlite3_error_offset(db) == -1);
    CHECK(sqlite3_get_autocommit(db) == 0 && sqlite3_changes(db) == 0);
    CHECK(sqlite3_reset(stmt) == SQLITE_MISMATCH);
    CHECK(sqlite3_finalize(stmt) == SQLITE_OK);
}

static void test_rowid(const char *schema) {
    sqlite3 *db = NULL;
    CHECK(sqlite3_open(":memory:", &db) == SQLITE_OK);
    CHECK(sqlite3_extended_result_codes(db, 1) == SQLITE_OK);
    exec(db, schema);
    exec(db, "INSERT INTO bounds VALUES(1,0,1)");
    exec(db, "SAVEPOINT edit");
    mismatch(db, "INSERT INTO bounds(rowid,id,lo,hi) VALUES('junk',7,0,1)");
    mismatch(db, "INSERT INTO bounds(rowid,lo,hi) VALUES(3.125,0,1)");
    exec(db, "INSERT INTO bounds(rowid,lo,hi) VALUES('8.0',0,1)");
    mismatch(db, "INSERT OR IGNORE INTO bounds(rowid,lo,hi) VALUES(9,0,1),('junk',0,1)");
    check_rows(db, "SELECT count(*)=2 AND min(id)=1 AND max(id)=8 FROM bounds");
    exec(db, "ROLLBACK TO edit");
    exec(db, "RELEASE edit");
    CHECK(sqlite3_get_autocommit(db) == 1);
    check_rows(db, "SELECT count(*)=1 AND min(id)=1 FROM bounds");
    exec(db, "INSERT INTO bounds VALUES('junk',0,1)");
    check_rows(db, "SELECT count(*)=2 AND min(id)=0 AND max(id)=1 FROM bounds");
    CHECK(sqlite3_close(db) == SQLITE_OK);
}

int main(void) {
    test_rowid("CREATE VIRTUAL TABLE bounds USING rtree(id,lo,hi)");
    test_rowid("CREATE VIRTUAL TABLE bounds USING rtree_i32(id,lo,hi)");
    puts("PASS RTree explicit rowid status and rollback");
}
