// SPDX-License-Identifier: Apache-2.0
// Link this client separately with each SQLite-compatible library.
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(test) do { \
    if (!(test)) { \
        fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #test); \
        exit(EXIT_FAILURE); \
    } \
} while (0)

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = NULL;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK && stmt);
    return stmt;
}

static void run(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = prepare(db, sql);
    CHECK(sqlite3_step(stmt) == SQLITE_DONE);
    CHECK(sqlite3_finalize(stmt) == SQLITE_OK);
}

static void counters(sqlite3 *db, int direct, int total, sqlite3_int64 rowid) {
    CHECK(sqlite3_changes(db) == direct);
    CHECK(sqlite3_changes64(db) == direct);
    CHECK(sqlite3_total_changes(db) == total);
    CHECK(sqlite3_total_changes64(db) == total);
    CHECK(sqlite3_last_insert_rowid(db) == rowid);
}

static void writes(sqlite3 *db) {
    run(db, "CREATE TABLE items(id INTEGER PRIMARY KEY, label TEXT UNIQUE)");
    run(db, "CREATE TABLE audit(item INTEGER)");
    run(db, "CREATE TRIGGER log_item AFTER INSERT ON items BEGIN INSERT INTO audit VALUES(new.id); END");
    run(db, "BEGIN");
    CHECK(!sqlite3_get_autocommit(db));
    run(db, "INSERT INTO items VALUES(4294967297,'first'),(4294967298,'second')");
    counters(db, 2, 4, 4294967298LL);

    // Rollback undoes the writes but preserves the completed statement's counters.
    run(db, "ROLLBACK");
    CHECK(sqlite3_get_autocommit(db));
    sqlite3_stmt *empty = prepare(db, "SELECT (SELECT count(*) FROM items) + (SELECT count(*) FROM audit)");
    CHECK(sqlite3_step(empty) == SQLITE_ROW);
    CHECK(sqlite3_column_type(empty, 0) == SQLITE_INTEGER && sqlite3_column_int64(empty, 0) == 0);
    CHECK(sqlite3_finalize(empty) == SQLITE_OK);
    counters(db, 2, 4, 4294967298LL);

    run(db, "INSERT INTO items VALUES(-4294967298,'kept')");
    counters(db, 1, 6, -4294967298LL);
    run(db, "INSERT OR IGNORE INTO items VALUES(7,'kept')");
    counters(db, 0, 6, -4294967298LL);
}

static void deferred_close(sqlite3 *db) {
    CHECK(!sqlite3_next_stmt(db, NULL));
    sqlite3_stmt *a = prepare(db, "SELECT label || 'A' FROM items");
    sqlite3_stmt *b = prepare(db, "SELECT label || 'B' FROM items");
    sqlite3_stmt *c = prepare(db, "SELECT label || 'C' FROM items");

    // Follow the provider's order and remove the middle statement.
    sqlite3_stmt *order[3], *prev = NULL;
    unsigned seen = 0;
    for (int i = 0; i < 3; ++i) {
        prev = sqlite3_next_stmt(db, prev);
        CHECK(prev);
        seen |= prev == a ? 1u : prev == b ? 2u : prev == c ? 4u : 0u;
        order[i] = prev;
    }
    CHECK(seen == 7 && !sqlite3_next_stmt(db, prev));
    sqlite3_stmt *first = order[0], *last = order[2];
    const char *expected = last == a ? "keptA" : last == b ? "keptB" : "keptC";
    CHECK(sqlite3_step(last) == SQLITE_ROW);
    const unsigned char *text = sqlite3_column_text(last, 0);
    CHECK(text && sqlite3_column_bytes(last, 0) == 5);
    CHECK(sqlite3_finalize(order[1]) == SQLITE_OK);
    CHECK(sqlite3_next_stmt(db, NULL) == first);
    CHECK(sqlite3_next_stmt(db, first) == last && !sqlite3_next_stmt(db, last));
    CHECK(sqlite3_step(first) == SQLITE_ROW);
    CHECK(sqlite3_column_text(first, 0));
    CHECK(sqlite3_close_v2(db) == SQLITE_OK);
    CHECK(sqlite3_finalize(first) == SQLITE_OK);
    CHECK(memcmp(text, expected, 6) == 0);
    CHECK(sqlite3_step(last) == SQLITE_DONE);
    CHECK(sqlite3_finalize(last) == SQLITE_OK);
}

int main(void) {
    sqlite3 *db = NULL, *reader = NULL;
    CHECK(sqlite3_open_v2(":memory:", &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, NULL) == SQLITE_OK);
    CHECK(sqlite3_open_v2(":memory:", &reader, SQLITE_OPEN_READONLY, NULL) == SQLITE_OK);
    CHECK(sqlite3_db_readonly(db, "MaIn") == 0);
    CHECK(sqlite3_db_readonly(db, "missing") == -1);
    CHECK(sqlite3_db_readonly(reader, "main") == 1);
    CHECK(sqlite3_get_autocommit(db));
    writes(db);
    counters(reader, 0, 0, 0);
    CHECK(sqlite3_close_v2(reader) == SQLITE_OK);
    deferred_close(db);
    puts("PASS rollback counters, statement iteration, read-only state and deferred close");
    return 0;
}
