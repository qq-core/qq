/* Link this client separately with each provider, using the same public header. */
#include <sqlite3.h>
#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #expr); exit(1); \
} } while (0)

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &s, NULL);
    if (rc) fprintf(stderr, "%s => %d %s\n", sql, rc, sqlite3_errmsg(db));
    CHECK(rc == SQLITE_OK && s && sqlite3_db_handle(s) == db);
    return s;
}

static void check_prepare(sqlite3 *db) {
    const char sql[] = " -- hi\nSELECT ';' AS v; SELECT 2";
    const char *tail = NULL;
    sqlite3_stmt *s = NULL;
    CHECK(sqlite3_prepare_v3(db, sql, -1, SQLITE_PREPARE_PERSISTENT, &s, &tail) == SQLITE_OK);
    CHECK(s && tail == strstr(sql, " SELECT 2"));
    CHECK(sqlite3_column_count(s) == 1 && !strcmp(sqlite3_column_name(s, 0), "v"));
    CHECK(sqlite3_step(s) == SQLITE_ROW && !strcmp((const char *)sqlite3_column_text(s, 0), ";"));
    CHECK(sqlite3_finalize(s) == SQLITE_OK);
    const char bounded[] = {'S','E','L','E','C','T',' ','1','2'};
    CHECK(sqlite3_prepare_v2(db, bounded, 8, &s, &tail) == SQLITE_OK && tail == bounded + 8);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 1);
    CHECK(sqlite3_finalize(s) == SQLITE_OK);
    const char empty[] = " \n; -- skip";
    CHECK(sqlite3_prepare_v2(db, empty, -1, &s, &tail) == SQLITE_OK && !s && tail == empty + strlen(empty));
    CHECK(sqlite3_prepare_v2(db, "SELECT )", -1, &s, NULL) == SQLITE_ERROR && !s);
    CHECK(sqlite3_errcode(db) == SQLITE_ERROR && strstr(sqlite3_errmsg(db), "syntax error"));
    CHECK(sqlite3_finalize(NULL) == SQLITE_OK);
}

static int freed;

static void destroy(void *ptr) {
    ++freed;
    free(ptr);
}

static char *copy(void) {
    char *s = malloc(4);
    CHECK(s);
    return memcpy(s, "a\0b", 4);
}

static void check_bind(sqlite3 *db) {
    sqlite3_stmt *s = prepare(db, "SELECT :a,?4,:a,?,?2,?3,?6,?7,?8,?9");
    CHECK(sqlite3_bind_parameter_count(s) == 9);
    CHECK(sqlite3_bind_parameter_index(s, ":a") == 1 && sqlite3_bind_parameter_index(s, "a") == 0);
    CHECK(!strcmp(sqlite3_bind_parameter_name(s, 4), "?4") && !sqlite3_bind_parameter_name(s, 5));
    CHECK(sqlite3_bind_blob(s, 10, copy(), 3, destroy) == SQLITE_RANGE && freed == 1);
    CHECK(sqlite3_bind_text(s, 1, copy(), 3, destroy) == SQLITE_OK);
    CHECK(sqlite3_bind_int64(s, 2, INT64_MIN) == SQLITE_OK);
    CHECK(sqlite3_bind_double(s, 3, -0.125) == SQLITE_OK);
    char data[] = "x\0y";
    CHECK(sqlite3_bind_blob(s, 4, data, 3, SQLITE_TRANSIENT) == SQLITE_OK);
    data[1] = '!';
    CHECK(sqlite3_bind_int(s, 5, INT_MIN) == SQLITE_OK);
    CHECK(sqlite3_bind_text(s, 6, "", -1, SQLITE_STATIC) == SQLITE_OK);
    CHECK(sqlite3_bind_zeroblob(s, 7, 0) == SQLITE_OK);
    CHECK(sqlite3_bind_null(s, 8) == SQLITE_OK);
    CHECK(sqlite3_bind_text(s, 9, NULL, 42, destroy) == SQLITE_OK && freed == 1);
    for (int pass = 0; pass < 2; ++pass) {
        CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_data_count(s) == 10);
        CHECK(sqlite3_column_type(s, 0) == SQLITE_TEXT && sqlite3_column_type(s, 1) == SQLITE_BLOB);
        const unsigned char *p = sqlite3_column_text(s, 0);
        const void *blob = sqlite3_column_blob(s, 1);
        CHECK(sqlite3_column_bytes(s, 1) == 3 && blob && !memcmp(blob, "x\0y", 3));
        CHECK(sqlite3_column_bytes(s, 2) == 3 && !memcmp(sqlite3_column_text(s, 2), "a\0b", 4));
        CHECK(sqlite3_column_int(s, 3) == INT_MIN && sqlite3_column_int64(s, 4) == INT64_MIN);
        CHECK(sqlite3_column_double(s, 5) == -0.125);
        CHECK(sqlite3_column_type(s, 6) == SQLITE_TEXT && sqlite3_column_text(s, 6)[0] == 0);
        CHECK(sqlite3_column_type(s, 7) == SQLITE_BLOB && !sqlite3_column_blob(s, 7));
        CHECK(sqlite3_column_type(s, 8) == SQLITE_NULL && !sqlite3_column_text(s, 8));
        CHECK(sqlite3_column_type(s, 9) == SQLITE_NULL && !sqlite3_column_bytes(s, 9));
        CHECK(sqlite3_column_bytes(s, 0) == 3 && p && !memcmp(p, "a\0b", 4));
        CHECK(sqlite3_bind_blob(s, 4, copy(), 3, destroy) == SQLITE_MISUSE && freed == pass + 2);
        CHECK(sqlite3_step(s) == SQLITE_DONE && sqlite3_data_count(s) == 0);
        CHECK(sqlite3_reset(s) == SQLITE_OK && freed == pass + 2);
    }
    CHECK(sqlite3_clear_bindings(s) == SQLITE_OK && freed == 4);
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    for (int i = 0; i < 10; ++i) CHECK(sqlite3_column_type(s, i) == SQLITE_NULL);
    CHECK(sqlite3_reset(s) == SQLITE_OK);
    CHECK(sqlite3_bind_blob(s, 1, copy(), 3, destroy) == SQLITE_OK);
    CHECK(sqlite3_bind_text(s, 1, copy(), 3, destroy) == SQLITE_OK && freed == 5);
    CHECK(sqlite3_finalize(s) == SQLITE_OK && freed == 6);
}

struct state { int calls, released; };

static void release(void *data) {
    struct state *s = data;
    CHECK(!s->released);
    ++s->released;
}

static void scalar(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct state *s = sqlite3_user_data(ctx);
    CHECK(s && !s->released && argc == 2);
    ++s->calls;
    if (sqlite3_value_type(argv[0]) == SQLITE_NULL) {
        sqlite3_result_error(ctx, "missing tag", -1);
        return;
    }
    CHECK(sqlite3_value_int64(argv[0]) == INT64_MAX);
    CHECK(sqlite3_value_type(argv[1]) == SQLITE_TEXT && sqlite3_value_bytes(argv[1]) == 3);
    CHECK(!memcmp(sqlite3_value_text(argv[1]), "a\0b", 3));
    char buf[] = "z\0q";
    sqlite3_result_text(ctx, buf, 3, SQLITE_TRANSIENT);
    memset(buf, 0, sizeof buf);
}

static int shortest(void *data, int na, const void *a, int nb, const void *b) {
    struct state *s = data;
    CHECK(s && !s->released && na == 3 && nb == 2 && !memcmp(a, "a\0b", 3) && !memcmp(b, "zz", 2));
    ++s->calls;
    return na - nb;
}

static void arity(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct state *s = sqlite3_user_data(ctx);
    CHECK(s && !s->released);
    ++s->calls;
    sqlite3_result_int(ctx, argc);
    (void)argv;
}

static void check_overloads(sqlite3 *db) {
    struct state any = {0}, one = {0}, busy = {0}, cmp = {0}, kept = {0}, mask = {0}, absent = {0};
    CHECK(!sqlite3_create_function_v2(db, "flex", -1, SQLITE_UTF8, &any, arity, NULL, NULL, release));
    CHECK(!sqlite3_create_collation_v2(db, "size", SQLITE_UTF8, &cmp, shortest, release));
    CHECK(!sqlite3_create_function_v2(db, "flex", 1, SQLITE_UTF8, &absent, NULL, NULL, NULL, release));
    CHECK(absent.released);
    sqlite3_stmt *s = prepare(db, "SELECT flex(1)");
    CHECK(sqlite3_step(s) == SQLITE_ROW && any.calls == 1);
    CHECK(!sqlite3_create_function_v2(db, "FLEX", 1, SQLITE_UTF8, &one, arity, NULL, NULL, release));
    int rc = sqlite3_create_function_v2(db, "flex", 1, SQLITE_UTF8, &busy, arity, NULL, NULL, release);
    CHECK(rc == SQLITE_BUSY && busy.released && !one.released);
    rc = sqlite3_create_collation_v2(db, "SIZE", SQLITE_UTF8, &kept, shortest, release);
    CHECK(rc == SQLITE_BUSY && !kept.released && !cmp.released);
    CHECK(!sqlite3_finalize(s));

    s = prepare(db, "SELECT flex(1), flex()");
    CHECK(sqlite3_step(s) == SQLITE_ROW && one.calls == 1 && any.calls == 2);
    CHECK(!sqlite3_reset(s));
    CHECK(!sqlite3_create_function_v2(db, "flex", 1, SQLITE_UTF8, &mask, NULL, NULL, NULL, release));
    CHECK(one.released && !mask.released && !any.released);
    CHECK(sqlite3_step(s) == SQLITE_ERROR && sqlite3_finalize(s) == SQLITE_ERROR);
    CHECK(sqlite3_prepare_v2(db, "SELECT flex(1)", -1, &s, NULL) == SQLITE_ERROR && !s);
    CHECK(strstr(sqlite3_errmsg(db), "wrong number of arguments"));
    CHECK(!sqlite3_create_function_v2(db, "flex", 1, SQLITE_UTF8, &kept, arity, NULL, NULL, release));
    CHECK(mask.released && !kept.released);
    CHECK(!sqlite3_create_function_v2(db, "flex", 1, SQLITE_UTF8, NULL, NULL, NULL, NULL, NULL));
    CHECK(!sqlite3_create_function_v2(db, "flex", -1, SQLITE_UTF8, NULL, NULL, NULL, NULL, NULL));
    CHECK(!sqlite3_create_collation_v2(db, "size", SQLITE_UTF8, NULL, NULL, NULL));
    CHECK(kept.released && any.released && cmp.released);
}

static void emit(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    CHECK(argc == 1);
    int before = freed;
    switch (sqlite3_value_int64(argv[0])) {
        case 0:
            sqlite3_result_blob(ctx, copy(), 3, destroy);
            sqlite3_result_text(ctx, copy(), -7, destroy);
            CHECK(freed == before + 1);
            break;
        case 1: sqlite3_result_blob(ctx, copy(), 0, destroy); break;
        case 2: sqlite3_result_text(ctx, "", 0, SQLITE_STATIC); break;
        case 3: sqlite3_result_double(ctx, NAN); break;
        case 4: sqlite3_result_int64(ctx, INT64_MIN); break;
        default:
            sqlite3_result_error(ctx, "first", -1);
            sqlite3_result_int(ctx, 42);
    }
}

static void check_results(sqlite3 *db) {
    CHECK(!sqlite3_create_function_v2(db, "emit", 1, SQLITE_UTF8, NULL, emit, NULL, NULL, NULL));
    int start = freed;
    sqlite3_stmt *s = prepare(db, "SELECT emit(0), emit(1), emit(2), emit(3), emit(4)");
    CHECK(sqlite3_step(s) == SQLITE_ROW && freed == start + 1);
    CHECK(sqlite3_column_bytes(s, 0) == 1 && !memcmp(sqlite3_column_text(s, 0), "a", 2));
    CHECK(sqlite3_column_type(s, 1) == SQLITE_BLOB && !sqlite3_column_bytes(s, 1) && !sqlite3_column_blob(s, 1));
    CHECK(sqlite3_column_type(s, 2) == SQLITE_TEXT && !sqlite3_column_bytes(s, 2) && sqlite3_column_text(s, 2));
    CHECK(sqlite3_column_type(s, 3) == SQLITE_NULL && sqlite3_column_int64(s, 4) == INT64_MIN);
    CHECK(sqlite3_step(s) == SQLITE_DONE && freed == start + 3 && !sqlite3_finalize(s));
    s = prepare(db, "SELECT emit(5)");
    CHECK(sqlite3_step(s) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "42"));
    CHECK(sqlite3_finalize(s) == SQLITE_ERROR);
}


static void check_open_flags(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open_v2(":memory:", &db, SQLITE_OPEN_READONLY, NULL));
    sqlite3_stmt *s = prepare(db, "CREATE TABLE t(v)");
    CHECK(!sqlite3_stmt_readonly(s) && sqlite3_step(s) == SQLITE_READONLY);
    CHECK(!sqlite3_stmt_busy(s) && sqlite3_finalize(s) == SQLITE_READONLY);
    CHECK(sqlite3_errcode(db) == SQLITE_READONLY && !sqlite3_close(db));

    CHECK(sqlite3_open_v2(":memory:", &db, SQLITE_OPEN_READWRITE, "missing-vfs") == SQLITE_ERROR);
    CHECK(db && sqlite3_errcode(db) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "no such vfs: missing-vfs"));
    CHECK(!sqlite3_close_v2(db));
}

static void check_prepare_flags(sqlite3 *db) {
    const char input[] = "SELECT * FROM json_each('[1]')";
    const char *tail = NULL;
    sqlite3_stmt *s = NULL;
    CHECK(sqlite3_prepare_v3(db, input, -1, SQLITE_PREPARE_NO_VTAB, &s, &tail) == SQLITE_ERROR);
    CHECK(!s && tail == input + strlen(input) && !strcmp(sqlite3_errmsg(db), "no such table: json_each"));
    CHECK(!sqlite3_prepare_v3(db, input, 0, SQLITE_PREPARE_NO_VTAB, &s, &tail));
    CHECK(!s && tail == input && sqlite3_errcode(db) == SQLITE_OK);
    const char shadow[] = "WITH json_each AS (SELECT 1) SELECT * FROM json_each;SELECT ?0";
    CHECK(!sqlite3_prepare_v3(db, shadow, -1, SQLITE_PREPARE_NO_VTAB, &s, &tail));
    CHECK(tail == strstr(shadow, "SELECT ?0") && sqlite3_stmt_readonly(s));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 1 && !sqlite3_finalize(s));
    s = prepare(db, "BEGIN");
    CHECK(sqlite3_stmt_readonly(s) && !sqlite3_finalize(s));
    s = prepare(db, "BEGIN IMMEDIATE");
    CHECK(!sqlite3_stmt_readonly(s) && !sqlite3_finalize(s));
}

static void check_stmt_status(sqlite3 *db) {
    sqlite3_stmt *s = prepare(db, "SELECT ?1");
    CHECK(!sqlite3_stmt_busy(s) && sqlite3_bind_int(s, 2, 1) == SQLITE_RANGE);
    CHECK(!sqlite3_clear_bindings(s) && !sqlite3_reset(s) && sqlite3_errcode(db) == SQLITE_RANGE);
    CHECK(!sqlite3_bind_int64(s, 1, INT64_MIN));
#if SQLITE_VERSION_NUMBER == 3055000
    CHECK(sqlite3_errcode(db) == SQLITE_RANGE);
#endif
    CHECK(!sqlite3_bind_double(s, 1, 1.25) && sqlite3_errcode(db) == SQLITE_OK);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_stmt_busy(s) && sqlite3_errcode(db) == SQLITE_ROW);
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_stmt_busy(s) && sqlite3_errcode(db) == SQLITE_DONE);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_double(s, 0) == 1.25);
    CHECK(!sqlite3_reset(s) && !sqlite3_stmt_busy(s) && sqlite3_errcode(db) == SQLITE_OK);
    CHECK(sqlite3_step(s) == SQLITE_ROW && !sqlite3_finalize(s) && sqlite3_errcode(db) == SQLITE_OK);

    s = prepare(db, "SELECT abs(?1)");
    CHECK(!sqlite3_bind_int64(s, 1, INT64_MIN));
    CHECK(sqlite3_step(s) == SQLITE_ERROR && !sqlite3_stmt_busy(s));
    CHECK(!sqlite3_finalize(prepare(db, "SELECT 1")) && sqlite3_errcode(db) == SQLITE_OK);
    CHECK(sqlite3_reset(s) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "integer overflow"));
    CHECK(!sqlite3_reset(s) && sqlite3_errcode(db) == SQLITE_ERROR);
    CHECK(sqlite3_step(s) == SQLITE_ERROR && sqlite3_finalize(s) == SQLITE_ERROR);
}

static void check_deferred_reuse(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open_v2("named", &db, SQLITE_OPEN_MEMORY | SQLITE_OPEN_READWRITE, NULL));
    sqlite3_stmt *s = prepare(db, "SELECT ?1");
    CHECK(!sqlite3_close_v2(db));
    CHECK(!sqlite3_bind_int(s, 1, 17) && sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 17);
    CHECK(!sqlite3_reset(s) && !sqlite3_bind_int(s, 1, 19));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 19);
    CHECK(!sqlite3_finalize(s));
}

struct script { sqlite3 *db; int rows, stop; };

static int script_row(void *data, int n, char **values, char **names) {
    struct script *s = data;
    CHECK(s && s->rows < 3 && names && values);
    CHECK(!sqlite3_exec(s->db, "SELECT 42", NULL, NULL, NULL));
    if (s->rows < 2) {
        CHECK(n == 3 && !strcmp(names[0], "num") && !strcmp(names[1], "missing") && !strcmp(names[2], "txt"));
        CHECK(!strcmp(values[0], s->rows ? "2" : "1") && !values[1] && values[2] && !*values[2]);
    } else {
        CHECK(n == 1 && !strcmp(names[0], "note") && !strcmp(values[0], ";ok"));
    }
    ++s->rows;
    return s->stop ? -1 : 0;
}

static void check_exec(sqlite3 *db) {
    const char *sql = "CREATE TABLE exec_test(i); INSERT INTO exec_test VALUES(1),(2);"
                      "SELECT 1 WHERE 0; -- skip\n"
                      "SELECT i AS num,NULL AS missing,'' AS txt FROM exec_test ORDER BY i;"
                      "SELECT ';ok' AS note; /* done */";
    struct script s = {db, 0, 0};
    char marker, *msg = &marker;
    CHECK(!sqlite3_exec(db, sql, script_row, &s, &msg) && !msg && s.rows == 3);
    s.rows = 0;
    s.stop = 1;
    sql = "SELECT i AS num,NULL AS missing,'' AS txt FROM exec_test ORDER BY i; DELETE FROM exec_test; SELECT )";
    CHECK(sqlite3_exec(db, sql, script_row, &s, &msg) == SQLITE_ABORT && s.rows == 1);
    CHECK(sqlite3_errcode(db) == SQLITE_ABORT && msg && !strcmp(msg, sqlite3_errmsg(db)));
    char *next = &marker;
    CHECK(!sqlite3_exec(db, NULL, script_row, &s, &next) && !next && sqlite3_errcode(db) == SQLITE_OK);
    CHECK(!strcmp(msg, "query aborted") && s.rows == 1);
    sqlite3_free(msg);
    sql = "INSERT INTO exec_test VALUES(3); SELECT ); DELETE FROM exec_test";
    CHECK(sqlite3_exec(db, sql, NULL, NULL, &msg) == SQLITE_ERROR && msg && strstr(msg, "syntax error"));
    sqlite3_free(msg);
    sql = "SELECT abs(-9223372036854775808); DELETE FROM exec_test";
    CHECK(sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "integer overflow"));
    sqlite3_stmt *count = prepare(db, "SELECT count(*) FROM exec_test");
    CHECK(sqlite3_step(count) == SQLITE_ROW && sqlite3_column_int(count, 0) == 3);
    CHECK(!sqlite3_finalize(count));
}

static void check_callbacks_and_close(sqlite3 *db) {
    struct state old = {0}, func = {0}, cmp = {0}, rejected = {0};
    CHECK(!sqlite3_create_function_v2(db, "mark", 2, SQLITE_UTF8, &old, scalar, NULL, NULL, release));
    CHECK(!sqlite3_create_function_v2(db, "MARK", 2, SQLITE_UTF8, &func, scalar, NULL, NULL, release));
    CHECK(old.released == 1);
    CHECK(!sqlite3_create_collation_v2(db, "shortest", SQLITE_UTF8, &cmp, shortest, release));
    sqlite3_stmt *s = prepare(db, "SELECT mark(?1,?2), ?2 COLLATE Shortest > 'zz'");
    CHECK(sqlite3_bind_text(s, 2, "a\0b", 3, SQLITE_STATIC) == SQLITE_OK);
    CHECK(sqlite3_step(s) == SQLITE_ERROR && sqlite3_errcode(db) == SQLITE_ERROR);
    CHECK(!strcmp(sqlite3_errmsg(db), "missing tag"));
    CHECK(sqlite3_reset(s) == SQLITE_ERROR);
    CHECK(!sqlite3_bind_int64(s, 1, INT64_MAX));
    CHECK(sqlite3_step(s) == SQLITE_ROW && func.calls == 2 && cmp.calls == 1);
    CHECK(sqlite3_column_bytes(s, 0) == 3 && !memcmp(sqlite3_column_text(s, 0), "z\0q", 4));
    CHECK(sqlite3_column_int(s, 1) == 1);
    int rc = sqlite3_create_function_v2(db, "mark", 2, SQLITE_UTF8, &rejected, scalar, NULL, NULL, release);
    CHECK(rc == SQLITE_BUSY && rejected.released == 1 && !func.released);
    sqlite3_stmt *other = prepare(db, "SELECT 1");
    CHECK(sqlite3_close(db) == SQLITE_BUSY && sqlite3_close_v2(db) == SQLITE_OK);
    CHECK(!func.released && !cmp.released);
    CHECK(!sqlite3_finalize(other) && !func.released && !cmp.released);
    CHECK(sqlite3_step(s) == SQLITE_DONE && sqlite3_finalize(s) == SQLITE_OK);
    CHECK(func.released == 1 && cmp.released == 1);
}

static void from_row(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    CHECK(argc == 1);
    sqlite3_stmt *s = sqlite3_user_data(ctx);
    sqlite3_result_value(ctx, sqlite3_column_value(s, sqlite3_value_int(argv[0])));
}

static void check_value_row(sqlite3_stmt *s) {
    CHECK(sqlite3_column_type(s, 0) == SQLITE_NULL);
    CHECK(sqlite3_column_type(s, 1) == SQLITE_BLOB && !sqlite3_column_bytes(s, 1) && !sqlite3_column_blob(s, 1));
    CHECK(sqlite3_column_type(s, 2) == SQLITE_INTEGER && sqlite3_column_int64(s, 2) == INT64_MIN);
    CHECK(sqlite3_column_type(s, 3) == SQLITE_INTEGER && sqlite3_column_int64(s, 3) == INT64_MAX);
    CHECK(sqlite3_column_type(s, 4) == SQLITE_TEXT && sqlite3_column_bytes(s, 4) == 3);
    CHECK(!memcmp(sqlite3_column_text(s, 4), "a\0b", 4));
    CHECK(sqlite3_column_type(s, 5) == SQLITE_BLOB && sqlite3_column_bytes(s, 5) == 3);
    CHECK(!memcmp(sqlite3_column_blob(s, 5), "a\0b", 3));
    CHECK(sqlite3_column_type(s, 6) == SQLITE_FLOAT && sqlite3_column_double(s, 6) == -0.125);
}

static void check_values(sqlite3 *db) {
    const char sql[] = "SELECT ?1,?2,?3,?4,?5,?6,?7";
    sqlite3_stmt *src = prepare(db, sql), *dst = prepare(db, sql);
    int start = freed;
    CHECK(!sqlite3_bind_zeroblob64(src, 2, 0));
    CHECK(!sqlite3_bind_int64(src, 3, INT64_MIN) && !sqlite3_bind_int64(src, 4, INT64_MAX));
    CHECK(!sqlite3_bind_text64(src, 5, copy(), 3, destroy, SQLITE_UTF8));
    CHECK(!sqlite3_bind_blob64(src, 6, copy(), 3, destroy) && !sqlite3_bind_double(src, 7, -0.125));
    CHECK(!sqlite3_create_function_v2(db, "from_row", 1, SQLITE_UTF8, src, from_row, NULL, NULL, NULL));
    sqlite3_stmt *out = prepare(db, "SELECT from_row(0),from_row(1),from_row(2),from_row(3),"
                                   "from_row(4),from_row(5),from_row(6)");
    CHECK(sqlite3_step(src) == SQLITE_ROW && sqlite3_step(out) == SQLITE_ROW);
    sqlite3_value *held[7];
    for (int i = 0; i < 7; ++i) {
        sqlite3_value *v = sqlite3_column_value(src, i);
        CHECK(v && !sqlite3_bind_value(dst, i + 1, v));
        held[i] = sqlite3_value_dup(v);
        CHECK(held[i] && sqlite3_value_type(held[i]) == sqlite3_column_type(src, i));
    }
    CHECK(!sqlite3_reset(src));
    for (int i = 1; i <= 7; ++i) CHECK(!sqlite3_bind_int(src, i, 42));
    CHECK(sqlite3_step(src) == SQLITE_ROW && sqlite3_column_int(src, 4) == 42 && freed == start + 2);
    check_value_row(out);
    CHECK(!sqlite3_finalize(out) && !sqlite3_reset(src));
    CHECK(!sqlite3_create_function_v2(db, "from_row", 1, SQLITE_UTF8, NULL, NULL, NULL, NULL, NULL));
    CHECK(!sqlite3_finalize(src) && sqlite3_step(dst) == SQLITE_ROW);
    check_value_row(dst);
    CHECK(!sqlite3_reset(dst) && !sqlite3_clear_bindings(dst));
    for (int i = 0; i < 7; ++i) {
        CHECK(!sqlite3_bind_value(dst, i + 1, held[i]));
        sqlite3_value_free(held[i]);
    }
    CHECK(sqlite3_step(dst) == SQLITE_ROW);
    check_value_row(dst);
    CHECK(!sqlite3_finalize(dst) && !sqlite3_value_dup(NULL));
    sqlite3_value_free(NULL);
}

static const sqlite3_uint64 oversized = UINT64_C(0x100000003);

static char *bytes65(void) {
    char *p = calloc(66, 1);
    CHECK(p);
    return memset(p, 'a', 65);
}

static void emit64(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    CHECK(argc == 1);
    switch (sqlite3_value_int(argv[0])) {
        case 0: sqlite3_result_text64(ctx, copy(), 3, destroy, SQLITE_UTF8); break;
        case 1: sqlite3_result_blob64(ctx, copy(), 3, destroy); break;
        case 2: CHECK(!sqlite3_result_zeroblob64(ctx, 3)); break;
        case 3: CHECK(sqlite3_result_zeroblob64(ctx, oversized) == SQLITE_TOOBIG); break;
        case 4: sqlite3_result_text64(ctx, bytes65(), 65, destroy, SQLITE_UTF8); break;
        case 5: sqlite3_result_blob64(ctx, bytes65(), 65, destroy); break;
    }
}

static void check_sizes(sqlite3 *db) {
    CHECK(!sqlite3_create_function_v2(db, "emit64", 1, SQLITE_UTF8, NULL, emit64, NULL, NULL, NULL));
    int start = freed;
    sqlite3_stmt *s = prepare(db, "SELECT emit64(0),emit64(1),emit64(2),?1");
    CHECK(!sqlite3_bind_int(s, 1, 17));
    CHECK(sqlite3_bind_int(s, 2, 18) == SQLITE_RANGE);
    CHECK(sqlite3_bind_zeroblob64(s, 1, oversized) == SQLITE_TOOBIG);
    CHECK(sqlite3_errcode(db) == SQLITE_RANGE);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 3) == 17);
    CHECK(sqlite3_column_type(s, 0) == SQLITE_TEXT && sqlite3_column_bytes(s, 0) == 3);
    CHECK(!memcmp(sqlite3_column_text(s, 0), "a\0b", 4));
    CHECK(sqlite3_column_type(s, 1) == SQLITE_BLOB && sqlite3_column_bytes(s, 1) == 3);
    CHECK(!memcmp(sqlite3_column_blob(s, 1), "a\0b", 3));
    CHECK(sqlite3_column_type(s, 2) == SQLITE_BLOB && sqlite3_column_bytes(s, 2) == 3);
    CHECK(!memcmp(sqlite3_column_blob(s, 2), "\0\0", 3) && !sqlite3_finalize(s) && freed == start + 2);
    s = prepare(db, "SELECT emit64(3)");
    CHECK(sqlite3_step(s) == SQLITE_TOOBIG && sqlite3_finalize(s) == SQLITE_TOOBIG);
}

static void check_size_limit(sqlite3 *db) {
    sqlite3_stmt *s = prepare(db, "SELECT ?1,?2");
    sqlite3_stmt *out = prepare(db, "SELECT emit64(?1)");
    int old = sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 64), start = freed;
    CHECK(!sqlite3_bind_int(s, 1, 17) && !sqlite3_bind_int(s, 2, 18));
    CHECK(sqlite3_bind_text64(s, 1, bytes65(), 65, destroy, SQLITE_UTF8) == SQLITE_TOOBIG && freed == start + 1);
    CHECK(sqlite3_errcode(db) == SQLITE_TOOBIG);
    CHECK(sqlite3_bind_blob64(s, 2, bytes65(), 65, destroy) == SQLITE_TOOBIG && freed == start + 2);
    CHECK(sqlite3_errcode(db) == SQLITE_TOOBIG);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 0) == SQLITE_NULL);
    CHECK(sqlite3_column_type(s, 1) == SQLITE_NULL && !sqlite3_finalize(s));
    for (int i = 4; i <= 5; ++i) {
        CHECK(!sqlite3_bind_int(out, 1, i) && sqlite3_step(out) == SQLITE_TOOBIG);
        CHECK(freed == start + i - 1 && sqlite3_reset(out) == SQLITE_TOOBIG);
    }
    CHECK(sqlite3_limit(db, SQLITE_LIMIT_LENGTH, old) == 64 && !sqlite3_finalize(out));
}

static void check_utf16(sqlite3 *db) {
    const uint16_t native[] = {0x6c34, 0xd83d, 0xde00, 0, 0x03a9, 0};
    const char utf8[] = "\xe6\xb0\xb4\xf0\x9f\x98\x80\0\xce\xa9";
    _Alignas(uint16_t) char be[] = "\x7f\x6c\x34\xd8\x3d\xde\0\0\0\x03\xa9";
    const char le[] = "\xff\xfe\x34\x6c\x3d\xd8\0\xde\0\0\xa9\x03";
    sqlite3_stmt *s = prepare(db, "SELECT ?1,?2,?3,?4,?5,?6,?7,?8");
    CHECK(!sqlite3_bind_text16(s, 1, native, -1, SQLITE_STATIC));
    CHECK(!sqlite3_bind_text16(s, 2, native, 10, SQLITE_STATIC));
    CHECK(!sqlite3_bind_text64(s, 3, be + 1, 10, SQLITE_TRANSIENT, SQLITE_UTF16BE));
    memset(be, 0, sizeof be);
    CHECK(!sqlite3_bind_text64(s, 4, le, 12, SQLITE_STATIC, SQLITE_UTF16BE));
    CHECK(!sqlite3_bind_text64(s, 5, le + 2, 10, SQLITE_STATIC, SQLITE_UTF16LE));
    CHECK(!sqlite3_bind_text64(s, 6, (const char *)native, 10, SQLITE_STATIC, SQLITE_UTF16));
    CHECK(!sqlite3_bind_text16(s, 7, native, 0, SQLITE_STATIC));
    CHECK(!sqlite3_bind_text16(s, 8, NULL, -1, SQLITE_STATIC));
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    for (int i = 0; i < 7; ++i) {
        int n = i == 0 ? 7 : i == 6 ? 0 : 10;
        const unsigned char *text = sqlite3_column_text(s, i);
        CHECK(text && sqlite3_column_bytes(s, i) == n && !memcmp(text, utf8, n) && !text[n]);
        n = i == 0 ? 6 : i == 6 ? 0 : 10;
        const unsigned char *wide = sqlite3_column_text16(s, i);
        CHECK(wide && sqlite3_column_bytes16(s, i) == n && !memcmp(wide, native, n));
        CHECK(!wide[n] && !wide[n + 1]);
    }
    CHECK(!sqlite3_column_text16(s, 7) && !sqlite3_column_bytes16(s, 7));
    CHECK(!sqlite3_finalize(s));
}

int main(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open_v2(":memory:", &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, NULL));
    check_open_flags();
    check_deferred_reuse();
    check_prepare(db);
    check_prepare_flags(db);
    check_stmt_status(db);
    check_bind(db);
    check_values(db);
    check_utf16(db);
    check_sizes(db);
    check_size_limit(db);
    check_overloads(db);
    check_results(db);
    check_exec(db);
    check_callbacks_and_close(db);
    CHECK(!sqlite3_close_v2(NULL));
    puts("PASS SQLite client, binds, row lifetimes, callbacks and deferred close");
    return 0;
}
