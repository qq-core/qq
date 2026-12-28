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
#define SETUP(x) do { if (!(x)) { fprintf(stderr, "%s line %d: %s\n", entry, __LINE__, #x); exit(1); } } while (0)
#define EXPECT(x) do { if (!(x)) { fprintf(stderr, "%s line %d: %s\n", entry, __LINE__, #x); ++failures; } } while (0)

static const char message[] = "value must be nonnegative";

static sqlite3_stmt *prepare(sqlite3 *db, int wide, int version, const char *sql) {
    const char *end = strchr(sql, ';');
    SETUP(end);
    size_t n = strlen(sql), boundary = (size_t)(end - sql) + 1;
    sqlite3_stmt *st = NULL;
    int rc;
    if (!wide) {
        const char *tail = NULL;
        if (!version) rc = sqlite3_prepare(db, sql, (int)n, &st, &tail);
        else if (version == 2) rc = sqlite3_prepare_v2(db, sql, (int)n, &st, &tail);
        else rc = sqlite3_prepare_v3(db, sql, (int)n, SQLITE_PREPARE_PERSISTENT, &st, &tail);
        EXPECT(tail == sql + boundary);
    } else {
        uint16_t text[128];
        const void *tail = NULL;
        SETUP(n < sizeof text / sizeof *text);
        for (size_t i = 0; i < n; ++i) text[i] = (unsigned char)sql[i];
        int bytes = (int)(n * sizeof text[0]);
        if (!version) rc = sqlite3_prepare16(db, text, bytes, &st, &tail);
        else if (version == 2) rc = sqlite3_prepare16_v2(db, text, bytes, &st, &tail);
        else rc = sqlite3_prepare16_v3(db, text, bytes, SQLITE_PREPARE_PERSISTENT, &st, &tail);
        EXPECT(tail == text + boundary);
    }
    SETUP(rc == SQLITE_OK && st);
    return st;
}

static void nonnegative(sqlite3_context *ctx, int argc, sqlite3_value **values) {
    SETUP(argc == 1);
    int n = sqlite3_value_int(values[0]);
    if (n >= 0) sqlite3_result_int(ctx, n);
    else {
        sqlite3_result_error(ctx, message, -1);
        sqlite3_result_error_code(ctx, SQLITE_CONSTRAINT_FUNCTION);
    }
}

static void diagnostics(sqlite3 *db, int code, int detail, int has_message) {
    EXPECT(sqlite3_errcode(db) == code);
    EXPECT(sqlite3_extended_errcode(db) == detail);
    EXPECT((strcmp(sqlite3_errmsg(db), message) == 0) == has_message);
}

static void failure(sqlite3 *db, int wide, int version, int extended, int reset) {
    int detail = SQLITE_CONSTRAINT_FUNCTION;
    int immediate = extended ? detail : SQLITE_CONSTRAINT;
    sqlite3_stmt *st = prepare(db, wide, version, "SELECT nonnegative(?1), ?2; SELECT 0");
    SETUP(!sqlite3_bind_int(st, 1, -1) && !sqlite3_bind_int(st, 2, 42));
    EXPECT(sqlite3_step(st) == (version ? immediate : SQLITE_ERROR));
    diagnostics(db, version ? immediate : SQLITE_ERROR, version ? detail : SQLITE_ERROR, version != 0);
    EXPECT(!sqlite3_stmt_busy(st));

    /* Reset reports the previously saved error under the current mask. */
    if (reset) {
        extended = !extended;
        SETUP(!sqlite3_extended_result_codes(db, extended));
    }
    int cleanup = extended ? detail : SQLITE_CONSTRAINT;
    if (reset) EXPECT(sqlite3_reset(st) == cleanup);
    else EXPECT(sqlite3_finalize(st) == cleanup);
    diagnostics(db, cleanup, detail, 1);
    if (!reset) return;

    EXPECT(!sqlite3_reset(st));
    SETUP(!sqlite3_bind_int(st, 1, 7));
    int rc = sqlite3_step(st);
    EXPECT(rc == SQLITE_ROW);
    if (rc == SQLITE_ROW) {
        EXPECT(sqlite3_column_type(st, 0) == SQLITE_INTEGER && sqlite3_column_int(st, 0) == 7);
        EXPECT(sqlite3_column_type(st, 1) == SQLITE_INTEGER && sqlite3_column_int(st, 1) == 42);
        EXPECT(sqlite3_step(st) == SQLITE_DONE);
    }
    EXPECT(!sqlite3_finalize(st));
}

static void check_busy(int wide, int version) {
    const char *base = getenv("TMPDIR");
    if (!base || !*base) base = "/tmp";
    char dir[4096], path[sizeof dir + 24];
    int n = snprintf(dir, sizeof dir, "%s/qqlite-prepare.XXXXXX", base);
    SETUP(n > 0 && (size_t)n < sizeof dir && mkdtemp(dir));
    /* The lock fixture uses a physical path even when TMPDIR is an alias. */
    char *physical = realpath(dir, NULL);
    SETUP(physical);
    n = snprintf(path, sizeof path, "%s/lock.db", physical);
    free(physical);
    SETUP(n > 0 && (size_t)n < sizeof path);
    sqlite3 *db = NULL, *lock = NULL;
    SETUP(!sqlite3_open(path, &lock));
    SETUP(!sqlite3_exec(lock, "PRAGMA journal_mode=DELETE; CREATE TABLE t(n)", NULL, NULL, NULL));
    SETUP(!sqlite3_open(path, &db));
    sqlite3_stmt *st = prepare(db, wide, version, "INSERT INTO t VALUES(1); SELECT 0");
    SETUP(!sqlite3_exec(lock, "BEGIN IMMEDIATE", NULL, NULL, NULL));
    EXPECT(sqlite3_step(st) == SQLITE_BUSY);
    SETUP(!sqlite3_exec(lock, "COMMIT", NULL, NULL, NULL));
    EXPECT(sqlite3_step(st) == SQLITE_DONE);
    EXPECT(!sqlite3_finalize(st));
    st = prepare(db, wide, version, "SELECT count(*) FROM t; SELECT 0");
    int rc = sqlite3_step(st);
    EXPECT(rc == SQLITE_ROW);
    if (rc == SQLITE_ROW) {
        EXPECT(sqlite3_column_type(st, 0) == SQLITE_INTEGER && sqlite3_column_int(st, 0) == 1);
        EXPECT(sqlite3_step(st) == SQLITE_DONE);
    }
    EXPECT(!sqlite3_finalize(st));
    SETUP(!sqlite3_close(db) && !sqlite3_close(lock));
    SETUP(!remove(path) && !rmdir(dir));
}

int main(void) {
    const char *names[2][3] = {
        {"prepare", "prepare_v2", "prepare_v3"},
        {"prepare16", "prepare16_v2", "prepare16_v3"},
    };
    const int versions[] = {0, 2, 3};
    for (int wide = 0; wide < 2; ++wide) {
        for (int i = 0; i < 3; ++i) {
            entry = names[wide][i];
            sqlite3 *db = NULL;
            SETUP(!sqlite3_open(":memory:", &db));
            SETUP(!sqlite3_create_function_v2(db, "nonnegative", 1, SQLITE_UTF8, NULL, nonnegative, NULL, NULL, NULL));
            for (int ext = 0; ext < 2; ++ext) {
                SETUP(!sqlite3_extended_result_codes(db, ext));
                failure(db, wide, versions[i], ext, 0);
                failure(db, wide, versions[i], ext, 1);
            }
            SETUP(!sqlite3_close(db));
            check_busy(wide, versions[i]);
        }
    }
    if (failures) return 1;
    puts("PASS prepare errors, retained bindings and busy retry for six entry points");
    return 0;
}
