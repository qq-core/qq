#include <sqlite3.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)

struct app {
    unsigned called[2], destroyed[2], made[2], registered_drops;
};

struct value {
    struct app *app;
    unsigned side, row;
    unsigned char bytes[4];
};

static void release_registration(void *data) {
    struct app *app = data;
    CHECK(++app->registered_drops == 1);
}

static void release_value(void *bytes) {
    struct value *value = (struct value *)((unsigned char *)bytes - offsetof(struct value, bytes));
    CHECK(value->app->registered_drops == 0);
    const unsigned bit = 1u << value->row;
    CHECK(value->app->made[value->side] & bit);
    CHECK(!(value->app->destroyed[value->side] & bit));
    value->app->destroyed[value->side] |= bit;
    free(value);
}

static void project(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    CHECK(argc == 2);
    struct app *app = sqlite3_user_data(ctx);
    const unsigned row = (unsigned)sqlite3_value_int(args[0]);
    const unsigned side = (unsigned)sqlite3_value_int(args[1]);
    CHECK(row >= 1 && row <= 4 && side <= 1);
    const unsigned bit = 1u << row;
    CHECK(app->registered_drops == 0 && !(app->made[side] & bit));
    app->called[side]++;
    app->made[side] |= bit;
    struct value *value = malloc(sizeof *value);
    CHECK(value);
    *value = (struct value){app, side, row, {(unsigned char)('A'+side), 0, (unsigned char)('0'+row), 0}};
    if (side) sqlite3_result_blob(ctx, value->bytes, 3, release_value);
    else sqlite3_result_text(ctx, (const char *)value->bytes, 3, release_value);
    if (!side && row == 3) {
        sqlite3_result_error(ctx, "late callback", -1);
        sqlite3_result_error_code(ctx, SQLITE_CONSTRAINT_FUNCTION);
    }
}

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = NULL;
    const int rc = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL);
    if (rc != SQLITE_OK) fprintf(stderr, "%s: %s\n", sql, sqlite3_errmsg(db));
    CHECK(rc == SQLITE_OK && stmt);
    return stmt;
}

static void check_bytes(const unsigned char *bytes, int size, unsigned side, unsigned row) {
    CHECK(bytes && size == 3);
    CHECK(bytes[0] == 'A'+side && bytes[1] == 0 && bytes[2] == '0'+row);
}

static void check_copy(sqlite3_value *value, unsigned side, unsigned row) {
    CHECK(value && sqlite3_value_type(value) == (side ? SQLITE_BLOB : SQLITE_TEXT));
    const unsigned char *bytes = side ? sqlite3_value_blob(value) : sqlite3_value_text(value);
    check_bytes(bytes, sqlite3_value_bytes(value), side, row);
}

static void check_column(sqlite3_stmt *stmt, unsigned side, unsigned row) {
    CHECK(sqlite3_column_type(stmt, 0) == (side ? SQLITE_BLOB : SQLITE_TEXT));
    const unsigned char *bytes = side ? sqlite3_column_blob(stmt, 0) : sqlite3_column_text(stmt, 0);
    check_bytes(bytes, sqlite3_column_bytes(stmt, 0), side, row);
}

static void next(sqlite3_stmt *stmt, unsigned side, unsigned row) {
    const int rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) fprintf(stderr, "side %u row %u returned %d\n", side, row, rc);
    CHECK(rc == SQLITE_ROW && sqlite3_stmt_busy(stmt));
    check_column(stmt, side, row);
}

int main(void) {
#ifdef CHECK_ORACLE_ID
    CHECK(sqlite3_libversion_number() == 3055000);
    CHECK(!strcmp(sqlite3_sourceid(),
        "2026-12-07 14:18:39 c63252be05c68d554991a6c822b67595ea358916c16f2c27d1c611000e56a985"));
#endif
    sqlite3 *db = NULL;
    struct app app = {0};
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!sqlite3_extended_result_codes(db, 1));
    CHECK(!sqlite3_exec(db, "CREATE TABLE t(n INTEGER PRIMARY KEY);INSERT INTO t VALUES(1),(2),(3),(4)",
        NULL, NULL, NULL));
    CHECK(!sqlite3_create_function_v2(db, "project", 2, SQLITE_UTF8, &app, project, NULL, NULL,
        release_registration));
    sqlite3_stmt *a = prepare(db, "SELECT project(n,0) FROM t ORDER BY n");
    sqlite3_stmt *b = prepare(db, "SELECT project(n,1) FROM t WHERE n>=2 ORDER BY n");
    next(a, 0, 1);
    sqlite3_value *text = sqlite3_value_dup(sqlite3_column_value(a, 0));
    next(b, 1, 2);
    sqlite3_value *blob = sqlite3_value_dup(sqlite3_column_value(b, 0));
    CHECK(app.called[0] == 1 && app.called[1] == 1);
    next(a, 0, 2);
    CHECK(sqlite3_step(a) == SQLITE_CONSTRAINT_FUNCTION);
    CHECK(sqlite3_errcode(db) == SQLITE_CONSTRAINT_FUNCTION && sqlite3_stmt_busy(b));
    CHECK(!strcmp(sqlite3_errmsg(db), "late callback"));
    check_column(b, 1, 2);
    CHECK(sqlite3_reset(a) == SQLITE_CONSTRAINT_FUNCTION && !sqlite3_stmt_busy(a));
    CHECK(!sqlite3_finalize(a));
    CHECK(!sqlite3_close_v2(db) && !app.registered_drops);
    next(b, 1, 3);
    next(b, 1, 4);
    CHECK(sqlite3_step(b) == SQLITE_DONE && !sqlite3_finalize(b));
    CHECK(app.called[0] == 3 && app.called[1] == 3);
    CHECK(app.destroyed[0] == 14 && app.destroyed[1] == 28 && app.registered_drops == 1);
    check_copy(text, 0, 1);
    check_copy(blob, 1, 2);
    sqlite3_value_free(text);
    sqlite3_value_free(blob);
    puts("PASS staggered text and blob ownership, late callback error, and deferred close");
    return 0;
}
