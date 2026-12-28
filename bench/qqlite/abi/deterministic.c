/* SPDX-License-Identifier: Apache-2.0 */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct variant {
    int arity, encoding, flags, base, drops;
};

struct test {
    sqlite3 *db;
    const char *name;
    int failures;
};

static void expect(struct test *t, int success, const char *what) {
    if (!success) {
        fprintf(stderr, "%s: %s (%s)\n", t->name, what, sqlite3_errmsg(t->db));
        ++t->failures;
    }
}

static int execute(struct test *t, const char *sql) {
    int rc = sqlite3_exec(t->db, sql, NULL, NULL, NULL);
    expect(t, rc == SQLITE_OK, sql);
    return rc == SQLITE_OK;
}

static void value(struct test *t, const char *sql, int wanted) {
    sqlite3_stmt *s = NULL;
    int ok = sqlite3_prepare_v2(t->db, sql, -1, &s, NULL) == SQLITE_OK &&
        sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 0) == SQLITE_INTEGER &&
        sqlite3_column_int(s, 0) == wanted && sqlite3_step(s) == SQLITE_DONE;
    expect(t, ok, sql);
    expect(t, sqlite3_finalize(s) == SQLITE_OK, "finalize integer query");
}

static void scalar(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    const struct variant *v = sqlite3_user_data(ctx);
    if (!v || v->drops || (v->arity >= 0 && v->arity != argc)) {
        sqlite3_result_error(ctx, "wrong callback", -1);
        return;
    }
    int result = v->base;
    for (int i = 0; i < argc; ++i) result += sqlite3_value_int(argv[i]);
    sqlite3_result_int(ctx, result);
}

static void destroy(void *user) {
    struct variant *v = user;
    ++v->drops;
}

static void attach(struct test *t, struct variant *v) {
    int rc = sqlite3_create_function_v2(t->db, "chosen", v->arity, v->encoding | v->flags,
        v, scalar, NULL, NULL, destroy);
    expect(t, rc == SQLITE_OK, "register chosen");
}

static void flags(struct test *t, int arity, const char *encoding, int wanted) {
    char sql[180];
    int n = snprintf(sql, sizeof sql,
        "SELECT flags FROM pragma_function_list WHERE name='chosen' AND NOT builtin AND narg=%d AND enc='%s'",
        arity, encoding);
    expect(t, n > 0 && (size_t)n < sizeof sql, "format function flags query");
    if (n > 0 && (size_t)n < sizeof sql) value(t, sql, wanted);
}

static void schema(struct test *t, const char *expr, int allowed, int generated) {
    static const struct {
        const char *format, *site, *drop;
    } sites[] = {
        {"CREATE TABLE g(x INTEGER,y INTEGER AS (%s) STORED)", "generated columns", "DROP TABLE g"},
        {"CREATE INDEX e ON sample(%s)", "index expressions", "DROP INDEX e"},
        {"CREATE INDEX p ON sample(x) WHERE %s>0", "partial index WHERE clauses", "DROP INDEX p"},
    };
    for (size_t i = 0; i < sizeof sites / sizeof *sites; ++i) {
        char sql[160], message[100];
        int n = snprintf(sql, sizeof sql, sites[i].format, expr);
        if (n <= 0 || (size_t)n >= sizeof sql) {
            expect(t, 0, "format schema statement");
            continue;
        }
        snprintf(message, sizeof message, "non-deterministic functions prohibited in %s", sites[i].site);
        int rc = sqlite3_exec(t->db, sql, NULL, NULL, NULL);
        expect(t, allowed ? rc == SQLITE_OK : rc == SQLITE_ERROR && !strcmp(sqlite3_errmsg(t->db), message), sql);
        if (rc != SQLITE_OK) continue;
        if (i == 0 && allowed && execute(t, "INSERT INTO g(x) VALUES(5)")) value(t, "SELECT y FROM g", generated);
        execute(t, sites[i].drop);
    }
}

static void close_test(struct test *t) {
    if (sqlite3_close(t->db) != SQLITE_OK) expect(t, 0, "close connection");
    else t->db = NULL;
}

static int start(struct test *t, const char *encoding) {
    int rc = sqlite3_open(":memory:", &t->db);
    expect(t, rc == SQLITE_OK, "open connection");
    return rc == SQLITE_OK && (!encoding || execute(t, encoding)) &&
        execute(t, "CREATE TABLE sample(x INTEGER); INSERT INTO sample VALUES(5)");
}

static int arity(void) {
    struct test t = {NULL, "arity and replacement", 0};
    struct variant broad = {-1, SQLITE_UTF8, SQLITE_DETERMINISTIC, 100, 0};
    struct variant exact = {1, SQLITE_UTF8, 0, 200, 0};
    struct variant replacement = {1, SQLITE_UTF8, SQLITE_DETERMINISTIC, 200, 0};
    if (!start(&t, NULL)) {
        close_test(&t);
        return t.failures;
    }
    schema(&t, "abs(x)", 1, 5);
    schema(&t, "randomblob(1)", 0, 0);
    attach(&t, &broad);
    attach(&t, &exact);
    flags(&t, -1, "utf8", SQLITE_DETERMINISTIC);
    flags(&t, 1, "utf8", 0);
    value(&t, "SELECT chosen(5)", 205);
    value(&t, "SELECT chosen(5,3)", 108);
    schema(&t, "chosen(x)", 0, 0);
    schema(&t, "chosen(x,3)", 1, 108);
    attach(&t, &replacement);
    expect(&t, exact.drops == 1 && broad.drops == 0 && replacement.drops == 0, "replace only exact callback");
    flags(&t, 1, "utf8", SQLITE_DETERMINISTIC);
    value(&t, "SELECT chosen(5)", 205);
    schema(&t, "chosen(x)", 1, 205);
    close_test(&t);
    expect(&t, broad.drops == 1 && exact.drops == 1 && replacement.drops == 1, "release callbacks once");
    return t.failures;
}

static int encoding(const char *name, const char *setting, int wide_wins) {
    struct test t = {NULL, name, 0};
    struct variant utf8 = {1, SQLITE_UTF8, SQLITE_DETERMINISTIC, 300, 0};
    struct variant utf16 = {1, SQLITE_UTF16LE, 0, 400, 0};
    if (!start(&t, setting)) {
        close_test(&t);
        return t.failures;
    }
    attach(&t, &utf8);
    attach(&t, &utf16);
    flags(&t, 1, "utf8", SQLITE_DETERMINISTIC);
    flags(&t, 1, "utf16le", 0);
    value(&t, "SELECT chosen(5)", wide_wins ? 405 : 305);
    schema(&t, "chosen(x)", !wide_wins, 305);
    close_test(&t);
    expect(&t, utf8.drops == 1 && utf16.drops == 1, "release both encodings once");
    return t.failures;
}

int main(void) {
#ifdef CHECK_ORACLE_ID
    if (strcmp(sqlite3_sourceid(), SQLITE_SOURCE_ID)) return EXIT_FAILURE;
#endif
    int failed = arity();
    failed += encoding("UTF-8", NULL, 0);
    failed += encoding("UTF-16LE", "PRAGMA encoding='UTF-16le'", 1);
    failed += encoding("UTF-16BE fallback", "PRAGMA encoding='UTF-16be'", 1);
    if (failed) return EXIT_FAILURE;
    puts("PASS schema expressions use the selected function's deterministic flag");
    return EXIT_SUCCESS;
}
