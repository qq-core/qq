/* SPDX-License-Identifier: Apache-2.0 */
#define _XOPEN_SOURCE 700
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static const char *entry;
static int failures;
#define REQUIRE(x) do { if (!(x)) { fprintf(stderr, "%s line %d: %s\n", entry, __LINE__, #x); exit(2); } } while (0)
#define EXPECT(x) do { if (!(x)) { fprintf(stderr, "%s line %d: %s\n", entry, __LINE__, #x); ++failures; } } while (0)

enum Prepare { LEGACY, LEGACY16, MODERN };

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql, enum Prepare mode) {
    sqlite3_stmt *stmt = NULL;
    int rc;
    if (mode == LEGACY16) {
        uint16_t text[128];
        size_t n = strlen(sql);
        REQUIRE(n < sizeof text / sizeof *text);
        for (size_t i = 0; i <= n; ++i) text[i] = (unsigned char)sql[i];
        rc = sqlite3_prepare16(db, text, -1, &stmt, NULL);
    } else if (mode == LEGACY) {
        rc = sqlite3_prepare(db, sql, -1, &stmt, NULL);
    } else {
        rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    }
    if (rc != SQLITE_OK) fprintf(stderr, "%s: %s\n", sql, sqlite3_errmsg(db));
    REQUIRE(rc == SQLITE_OK && stmt);
    return stmt;
}

static void exec(sqlite3 *db, const char *sql) {
    int rc = sqlite3_exec(db, sql, NULL, NULL, NULL);
    if (rc != SQLITE_OK) fprintf(stderr, "%s: %s\n", sql, sqlite3_errmsg(db));
    REQUIRE(rc == SQLITE_OK);
}

static int scalar(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = prepare(db, sql, MODERN);
    REQUIRE(sqlite3_step(stmt) == SQLITE_ROW);
    int value = sqlite3_column_int(stmt, 0);
    REQUIRE(sqlite3_step(stmt) == SQLITE_DONE && sqlite3_finalize(stmt) == SQLITE_OK);
    return value;
}

static void row(sqlite3_stmt *stmt, int first, int second) {
    int rc = sqlite3_step(stmt);
    EXPECT(rc == SQLITE_ROW);
    if (rc == SQLITE_ROW) {
        EXPECT(sqlite3_column_int(stmt, 0) == first && sqlite3_column_int(stmt, 1) == second);
        EXPECT(sqlite3_step(stmt) == SQLITE_DONE);
    }
    EXPECT(sqlite3_finalize(stmt) == SQLITE_OK);
}

static void schema_error(sqlite3 *db, sqlite3_stmt *stmt) {
    EXPECT(sqlite3_step(stmt) == SQLITE_ERROR);
    EXPECT(sqlite3_errcode(db) == SQLITE_ERROR);
    EXPECT(sqlite3_reset(stmt) == SQLITE_SCHEMA);
    EXPECT(sqlite3_errcode(db) == SQLITE_SCHEMA);
    EXPECT(strcmp(sqlite3_errmsg(db), "database schema has changed") == 0);
    exec(db, "SELECT 1");
    EXPECT(sqlite3_step(stmt) == SQLITE_ERROR);
    EXPECT(sqlite3_errcode(db) == SQLITE_OK);
    EXPECT(sqlite3_finalize(stmt) == SQLITE_SCHEMA);
    EXPECT(sqlite3_errcode(db) == SQLITE_OK);
}

static void isolated_schemas(void) {
    entry = "attached schema";
    sqlite3 *db = NULL;
    REQUIRE(sqlite3_open(":memory:", &db) == SQLITE_OK);
    exec(db, "CREATE TABLE main.t(a); INSERT INTO main.t VALUES(7);"
             "ATTACH ':memory:' AS aux; CREATE TABLE aux.u(b); INSERT INTO aux.u VALUES(11)");
    sqlite3_stmt *primary = prepare(db, "SELECT a, ?1 FROM main.t", LEGACY);
    sqlite3_stmt *aux = prepare(db, "SELECT b, ?1 FROM aux.u", LEGACY16);
    REQUIRE(sqlite3_bind_int(primary, 1, 41) == SQLITE_OK);
    REQUIRE(sqlite3_bind_int(aux, 1, 43) == SQLITE_OK);
    exec(db, "UPDATE main.t SET a=8; CREATE TABLE IF NOT EXISTS main.t(a); CREATE TABLE aux.other(c)");
    schema_error(db, aux);
    row(primary, 8, 41);
    entry = "main schema";
    sqlite3_stmt *local = prepare(db, "SELECT a FROM main.t", LEGACY);
    exec(db, "CREATE TABLE main.other(c)");
    schema_error(db, local);
    REQUIRE(sqlite3_close(db) == SQLITE_OK);
}

static void peer_schema(const char *path, int lock) {
    entry = lock ? "peer lock" : "peer schema";
    sqlite3 *db = NULL, *peer = NULL;
    REQUIRE(sqlite3_open(path, &db) == SQLITE_OK);
    exec(db, "PRAGMA journal_mode=DELETE; CREATE TABLE t(a); INSERT INTO t VALUES(7)");
    REQUIRE(sqlite3_open(path, &peer) == SQLITE_OK);
    const char *sql = "INSERT INTO main.t VALUES(?1) RETURNING rowid,a";
    sqlite3_stmt *legacy = prepare(db, sql, lock ? LEGACY16 : LEGACY);
    REQUIRE(sqlite3_bind_int(legacy, 1, 41) == SQLITE_OK);
    if (!lock) {
        sqlite3_stmt *modern = prepare(db, sql, MODERN);
        REQUIRE(sqlite3_bind_int(modern, 1, 43) == SQLITE_OK);
        exec(peer, "CREATE TABLE main.other(c)");
        schema_error(db, legacy);
        EXPECT(sqlite3_changes64(db) == 1 && sqlite3_total_changes64(db) == 1);
        EXPECT(sqlite3_last_insert_rowid(db) == 1 && scalar(db, "SELECT count(*) FROM t") == 1);
        row(modern, 2, 43);
        EXPECT(sqlite3_total_changes64(db) == 2 && scalar(db, "SELECT sum(a) FROM t") == 50);
    } else {
        exec(peer, "DROP TABLE main.t; BEGIN IMMEDIATE");
        REQUIRE(sqlite3_busy_timeout(db, 0) == SQLITE_OK);
        EXPECT(sqlite3_step(legacy) == SQLITE_BUSY);
        EXPECT(sqlite3_changes64(db) == 0 && sqlite3_total_changes64(db) == 1);
        exec(peer, "COMMIT");
        EXPECT(sqlite3_step(legacy) == SQLITE_ERROR);
        EXPECT(sqlite3_finalize(legacy) == SQLITE_SCHEMA);
        EXPECT(sqlite3_total_changes64(db) == 1 && sqlite3_last_insert_rowid(db) == 1);
        exec(peer, "BEGIN IMMEDIATE; ROLLBACK");
    }
    REQUIRE(sqlite3_close(peer) == SQLITE_OK && sqlite3_close(db) == SQLITE_OK);
    REQUIRE(remove(path) == 0);
}

int main(void) {
    isolated_schemas();
    entry = "temporary database";
    const char *base = getenv("TMPDIR");
    if (!base || !*base) base = "/tmp";
    char dir[4096], path[4096];
    int n = snprintf(dir, sizeof dir, "%s/qqlite-schema.XXXXXX", base);
    REQUIRE(n > 0 && (size_t)n < sizeof dir && mkdtemp(dir));
    char *physical = realpath(dir, NULL);
    REQUIRE(physical);
    n = snprintf(path, sizeof path, "%s/main.db", physical);
    free(physical);
    REQUIRE(n > 0 && (size_t)n < sizeof path);
    peer_schema(path, 0);
    peer_schema(path, 1);
    REQUIRE(rmdir(dir) == 0);
    if (failures) return 1;
    puts("PASS schema cookies, lock order and reprepare");
    return 0;
}
