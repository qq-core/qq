/* SPDX-License-Identifier: Apache-2.0 */
#include <sqlite3.h>
#include <stdio.h>
#include <string.h>

// The input fits 64 bytes. Reading it in a UTF-16 database takes 66.
static const char text[] = "012345678901234567890123456789012";

static int check(sqlite3 *db, const char *sql, int flag, int expected) {
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK || !stmt) {
        fprintf(stderr, "%s prepare failed\n", sql);
        return 0;
    }
    int bind = sqlite3_bind_text(stmt, 1, text, (int)sizeof text - 1, SQLITE_STATIC);
    if (bind == SQLITE_OK && flag >= 0) bind = sqlite3_bind_int(stmt, 2, flag);
    int step = bind == SQLITE_OK ? sqlite3_step(stmt) : -1;
    int ok = bind == SQLITE_OK && step == expected;
    if (step == SQLITE_ROW) {
        int type = sqlite3_column_type(stmt, 0);
        if (flag == 0) {
            ok &= type == SQLITE_INTEGER && sqlite3_column_int(stmt, 0) == 0;
        } else {
            const unsigned char *value = sqlite3_column_text(stmt, 0);
            ok &= type == SQLITE_TEXT && value && sqlite3_column_bytes(stmt, 0) == (int)sizeof text - 1 &&
                  !memcmp(value, text, sizeof text - 1);
        }
        ok &= sqlite3_step(stmt) == SQLITE_DONE;
    }
    int final = sqlite3_finalize(stmt);
    ok &= final == (expected == SQLITE_TOOBIG ? SQLITE_TOOBIG : SQLITE_OK);
    if (!ok) fprintf(stderr, "%s flag=%d bind=%d step=%d expected=%d finalize=%d\n",
                     sql, flag, bind, step, expected, final);
    return ok;
}

static int rows(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    int n = -1;
    if (sqlite3_prepare_v2(db, "SELECT count(*) FROM t", -1, &stmt, NULL) == SQLITE_OK && stmt &&
        sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_INTEGER) {
        n = sqlite3_column_int(stmt, 0);
        if (sqlite3_step(stmt) != SQLITE_DONE) n = -1;
    }
    return sqlite3_finalize(stmt) == SQLITE_OK ? n : -1;
}

static int change(sqlite3 *db, const char *sql, int expected, int before, int after) {
    int start = rows(db);
    int ok = check(db, sql, -1, expected);
    int changes = sqlite3_changes(db);
    int end = rows(db);
    if (start != before || end != after || changes != (before != after)) {
        fprintf(stderr, "%s rows=%d->%d expected=%d->%d changes=%d\n",
                sql, start, end, before, after, changes);
        return 0;
    }
    return ok;
}

static int exercise(sqlite3 *db, const char *encoding, int wide) {
    char init[80];
    int n = snprintf(init, sizeof init, "PRAGMA encoding='%s'; CREATE TABLE t(x)", encoding);
    if (n < 0 || (size_t)n >= sizeof init || sqlite3_exec(db, init, NULL, NULL, NULL) != SQLITE_OK) return 0;

    const char *branch = "SELECT CASE WHEN ?2 THEN ?1 ELSE 0 END";
    const char *insert = "INSERT INTO t VALUES(?1)";
    int selected = wide ? SQLITE_TOOBIG : SQLITE_ROW;
    int changed = wide ? SQLITE_TOOBIG : SQLITE_DONE;
    int ok = sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 64) >= 64;
    ok &= check(db, "SELECT ?1", -1, selected);
    ok &= check(db, "SELECT ?2", 0, SQLITE_ROW);
    ok &= check(db, "SELECT ?1 WHERE 0", -1, SQLITE_DONE);
    ok &= check(db, branch, 0, SQLITE_ROW);
    ok &= check(db, branch, 1, selected);
    ok &= change(db, "INSERT INTO t SELECT ?1 WHERE 0", SQLITE_DONE, 0, 0);
    ok &= change(db, insert, changed, 0, !wide);

    // Give DELETE the same starting row even if the earlier INSERT failed.
    ok &= sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 128) == 64;
    ok &= sqlite3_exec(db, "DELETE FROM t", NULL, NULL, NULL) == SQLITE_OK;
    ok &= change(db, insert, SQLITE_DONE, 0, 1);
    ok &= sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 64) == 128;
    ok &= change(db, "DELETE FROM t WHERE x=?1", changed, 1, wide);
    return ok;
}

int main(void) {
    const char *encodings[] = {"UTF-8", "UTF-16le", "UTF-16be"};
    int ok = 1;
    for (int i = 0; i < 3; ++i) {
        sqlite3 *db = NULL;
        int pass = sqlite3_open(":memory:", &db) == SQLITE_OK && exercise(db, encodings[i], i != 0);
        pass &= sqlite3_close(db) == SQLITE_OK;
        if (!pass) fprintf(stderr, "%s parameter length checks failed\n", encodings[i]);
        ok &= pass;
    }
    if (ok) puts("PASS parameter byte limits for executed and skipped expressions, inserts and deletes");
    return !ok;
}
