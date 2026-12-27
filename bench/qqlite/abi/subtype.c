/* Scalar callbacks can inspect and forward subtypes. Storage and binding have separate rules. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

static sqlite3 *db;
static sqlite3_stmt *source;

static sqlite3_stmt *prepare(const char *sql) {
    sqlite3_stmt *s = NULL;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK && s);
    return s;
}

static void finish(sqlite3_stmt *s) {
    CHECK(sqlite3_step(s) == SQLITE_DONE);
    CHECK(sqlite3_finalize(s) == SQLITE_OK);
}

static void mark(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    CHECK(argc == 2);
    sqlite3_result_value(ctx, v[0]);
    sqlite3_result_subtype(ctx, (unsigned)sqlite3_value_int(v[1]));
}

static void inspect(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    CHECK(argc == 1);
    unsigned code = sqlite3_value_subtype(v[0]);
    sqlite3_value *copy = sqlite3_value_dup(v[0]);
    CHECK(copy);
    CHECK(sqlite3_value_subtype(copy) == (sqlite3_value_type(v[0]) == SQLITE_NULL ? 0 : code));
    sqlite3_value_free(copy);
    sqlite3_result_int(ctx, (int)code);
}

static void pass(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    CHECK(argc == 1);
    sqlite3_result_value(ctx, v[0]);
}

static void replace(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    CHECK(argc == 1);
    sqlite3_result_value(ctx, v[0]);
    sqlite3_result_subtype(ctx, 11);
    sqlite3_result_int(ctx, 3);
}

static void pack(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    CHECK(argc == 6);
    sqlite3_int64 tags = 0;
    for (int i = 0; i < argc; ++i) tags = tags * 256 + sqlite3_value_subtype(v[i]);
    sqlite3_result_int64(ctx, tags);
}

static void borrowed(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    (void)v;
    CHECK(argc == 0 && source);
    sqlite3_result_value(ctx, sqlite3_column_value(source, 0));
}

static void nested(sqlite3_context *ctx, int argc, sqlite3_value **v) {
    CHECK(argc == 1 && sqlite3_value_subtype(v[0]) == 43);
    sqlite3_stmt *s = prepare("SELECT peek(tag('nested',99))");
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 99);
    finish(s);
    CHECK(sqlite3_value_subtype(v[0]) == 43);
    sqlite3_result_value(ctx, v[0]);
}

static void setup(const char *name, int n, void (*f)(sqlite3_context *, int, sqlite3_value **)) {
    int flags = SQLITE_UTF8 | SQLITE_SUBTYPE | SQLITE_RESULT_SUBTYPE;
    CHECK(sqlite3_create_function_v2(db, name, n, flags, NULL, f, NULL, NULL, NULL) == SQLITE_OK);
}

static void scalar(void) {
    sqlite3_stmt *s = prepare("SELECT peek(tag(3,511)),peek(tag(NULL,23)),peek(tag(x'4100',-1)),"
                              "subtype(forward_tag(tag(2.5,256))),peek(replace_tag(json('[2]'))),"
                              "peek(nested_tag(tag(7,43))),peek(tag(tag(8,10),20))");
    const int want[] = {255, 23, 255, 0, 0, 43, 20};
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_count(s) == 7);
    for (int i = 0; i < 7; ++i) CHECK(sqlite3_column_int(s, i) == want[i]);
    finish(s);
    s = prepare("SELECT pack_tags(tag(4,1),tag(5.2,2),tag(NULL,3),tag(x'00',4),tag('hi',5),tag(1,6))");
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int64(s, 0) == 0x010203040506LL);
    finish(s);
}

static void documents(void) {
    sqlite3_stmt *s = prepare("SELECT peek(json('[1]')),peek(jsonb('[1]')),peek(forward_tag(json('{}'))),"
                              "json_array(tag('[2]',330),tag('[3]',0),forward_tag(json('[4]'))),"
                              "json_object('k',tag('[5]',74))");
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == 'J' && !sqlite3_column_int(s, 1) && sqlite3_column_int(s, 2) == 'J');
    CHECK(!strcmp((const char *)sqlite3_column_text(s, 3), "[[2],\"[3]\",[4]]"));
    CHECK(!strcmp((const char *)sqlite3_column_text(s, 4), "{\"k\":[5]}"));
    finish(s);
}

static void columns(void) {
    source = prepare("SELECT tag('[6]',74),tag(x'00',55),tag(NULL,17)");
    CHECK(sqlite3_step(source) == SQLITE_ROW);
    const unsigned want[] = {'J', 55, 0};
    for (int i = 0; i < 3; ++i) {
        sqlite3_value *copy = sqlite3_value_dup(sqlite3_column_value(source, i));
        CHECK(copy && sqlite3_value_subtype(copy) == want[i]);
        sqlite3_value_free(copy);
    }
    sqlite3_stmt *s = prepare("SELECT peek(?1),peek(borrowed_tag()),json_array(?1,borrowed_tag())");
    CHECK(sqlite3_bind_value(s, 1, sqlite3_column_value(source, 0)) == SQLITE_OK);
    CHECK(sqlite3_step(s) == SQLITE_ROW && !sqlite3_column_int(s, 0) && sqlite3_column_int(s, 1) == 'J');
    CHECK(!strcmp((const char *)sqlite3_column_text(s, 2), "[\"[6]\",[6]]"));
    finish(s);
    finish(source);
    source = NULL;
}

static void stored(void) {
    CHECK(!sqlite3_exec(db, "CREATE TABLE t(v,w)", NULL, NULL, NULL));
    sqlite3_stmt *s = prepare("INSERT INTO t VALUES(tag('[7]',74),tag(1,88)) RETURNING peek(v),peek(w)");
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 'J' && sqlite3_column_int(s, 1) == 88);
    finish(s);
    s = prepare("SELECT peek(v),peek(w),json_array(v) FROM t");
    CHECK(sqlite3_step(s) == SQLITE_ROW && !sqlite3_column_int(s, 0) && !sqlite3_column_int(s, 1));
    CHECK(!strcmp((const char *)sqlite3_column_text(s, 2), "[\"[7]\"]"));
    finish(s);
    s = prepare("SELECT peek(v),peek(w) FROM (SELECT tag('[8]',74) AS v,tag(1,88) AS w)");
    CHECK(sqlite3_step(s) == SQLITE_ROW && !sqlite3_column_int(s, 0) && !sqlite3_column_int(s, 1));
    finish(s);
}

int main(void) {
    CHECK(!sqlite3_open(":memory:", &db));
    setup("tag", 2, mark);
    setup("peek", 1, inspect);
    setup("forward_tag", 1, pass);
    setup("replace_tag", 1, replace);
    setup("pack_tags", 6, pack);
    setup("borrowed_tag", 0, borrowed);
    setup("nested_tag", 1, nested);
    scalar();
    documents();
    columns();
    stored();
    CHECK(!sqlite3_close_v2(db));
    puts("PASS scalar subtypes, nested calls, JSON arguments, column copies, binding and storage");
    return 0;
}
