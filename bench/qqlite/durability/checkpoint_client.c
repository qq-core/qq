// Exercise a linked provider through the public SQLite statement API.
#include <sqlite3.h>
#include <stdio.h>
#include <string.h>

static const char *statement(const char *mode) {
    if (!strcmp(mode, "passive")) return "PRAGMA wal_checkpoint(PASSIVE)";
    if (!strcmp(mode, "full")) return "PRAGMA wal_checkpoint(FULL)";
    if (!strcmp(mode, "restart")) return "PRAGMA wal_checkpoint(RESTART)";
    if (!strcmp(mode, "truncate")) return "PRAGMA wal_checkpoint(TRUNCATE)";
    return NULL;
}

int main(int argc, char **argv) {
#ifdef ORACLE
    if (argc == 1) {
        printf("%s %s\n", sqlite3_libversion(), sqlite3_sourceid());
        return 0;
    }
#endif
    const char *sql = argc == 3 ? statement(argv[2]) : NULL;
    if (!sql) return 2;
    sqlite3 *db = NULL;
    sqlite3_stmt *stmt = NULL;
    int rc = sqlite3_open_v2(argv[1], &db, SQLITE_OPEN_READWRITE, NULL);
    if (rc != SQLITE_OK) goto failed;
    rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc != SQLITE_OK || !stmt) goto failed;
    rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW || sqlite3_column_count(stmt) != 3) goto failed;
    long long values[3];
    for (int i = 0; i < 3; ++i) {
        if (sqlite3_column_type(stmt, i) != SQLITE_INTEGER) goto failed;
        values[i] = sqlite3_column_int64(stmt, i);
    }
    rc = sqlite3_step(stmt);
    if (rc != SQLITE_DONE) goto failed;
    rc = sqlite3_finalize(stmt);
    stmt = NULL;
    if (rc != SQLITE_OK) goto failed;
    if (sqlite3_close(db) != SQLITE_OK) return 1;
    printf("%lld %lld %lld\n", values[0], values[1], values[2]);
    return 0;
failed:
    fprintf(stderr, "%s returned %d (%s)\n", sql, rc, db ? sqlite3_errmsg(db) : "open failed");
    if (stmt) sqlite3_finalize(stmt);
    if (db) sqlite3_close(db);
    return 1;
}
