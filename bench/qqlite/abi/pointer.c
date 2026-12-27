/* A typed C pointer is a SQL NULL. Only a callback that asks for the matching type can borrow it. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct item {
    int number, drops;
};

static sqlite3 *db;
static sqlite3_stmt *source;
static const char label[] = "example.item";
static char lookup[] = "example.item";
static int null_drops;

static void release(void *p) {
    struct item *item = p;
    if (item) {
        CHECK(!item->drops);
        ++item->drops;
    } else ++null_drops;
}

static sqlite3_stmt *prepare(const char *sql) {
    sqlite3_stmt *s = NULL;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK && s);
    return s;
}

static void read_item(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    CHECK(argc == 1);
    sqlite3_value *v = args[0];
    CHECK(!sqlite3_value_pointer(v, "example.Item"));
    CHECK(!sqlite3_value_pointer(v, "example"));
    struct item *item = sqlite3_value_pointer(v, lookup);
    if (!item) {
        sqlite3_result_int(ctx, -1);
        return;
    }
    CHECK(!item->drops && sqlite3_value_type(v) == SQLITE_NULL);
    CHECK(sqlite3_value_int64(v) == 0 && sqlite3_value_double(v) == 0.0);
    CHECK(!sqlite3_value_text(v) && !sqlite3_value_blob(v) && !sqlite3_value_bytes(v));
    CHECK(sqlite3_value_pointer(v, lookup) == item);
    sqlite3_value *copy = sqlite3_value_dup(v);
    CHECK(copy && sqlite3_value_type(copy) == SQLITE_NULL);
    CHECK(!sqlite3_value_pointer(copy, lookup));
    sqlite3_value_free(copy);
    sqlite3_result_int(ctx, item->number);
}

/* The same out-parameter pattern is used to obtain an extension API table. */
static void get_item(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    CHECK(argc == 1);
    struct item **out = sqlite3_value_pointer(args[0], "example.item_ptr");
    CHECK(out && !*out && !sqlite3_value_pointer(args[0], lookup));
    *out = sqlite3_user_data(ctx);
}

static void echo_item(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    CHECK(argc == 1);
    sqlite3_result_value(ctx, args[0]);
}

static void borrow_column(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    (void)args;
    CHECK(argc == 0 && source);
    sqlite3_result_value(ctx, sqlite3_column_value(source, 1));
}

static void make_item(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    CHECK(argc == 1);
    struct item *items = sqlite3_user_data(ctx);
    int i = sqlite3_value_int(args[0]);
    CHECK(i >= 0 && i < 4 && !items[i].drops);
    sqlite3_result_pointer(ctx, &items[i], label, release);
    if (i == 1) {
        sqlite3_result_pointer(ctx, &items[2], lookup, release);
        CHECK(items[1].drops == 1);
    } else if (i == 3) {
        sqlite3_result_error(ctx, "discard item", -1);
    }
}

static void check_column(sqlite3_stmt *s, int expected) {
    source = s;
    sqlite3_stmt *copy = prepare("SELECT read_item(?1),read_item(borrow_column())");
    CHECK(!sqlite3_bind_value(copy, 1, sqlite3_column_value(s, 1)));
    CHECK(sqlite3_step(copy) == SQLITE_ROW && sqlite3_column_int(copy, 0) == -1);
    CHECK(sqlite3_column_int(copy, 1) == expected);
    CHECK(!sqlite3_finalize(copy));
    source = NULL;
}

static void bind_lifetime(void) {
    struct item a = {41, 0}, b = {42, 0}, rejected = {43, 0}, active = {44, 0};
    sqlite3_stmt *s = prepare("SELECT read_item(?1),?1,typeof(?1),read_item(?1),read_item(NULL),read_item(41)");
    CHECK(sqlite3_bind_pointer(s, 2, &rejected, label, release) == SQLITE_RANGE && rejected.drops == 1);
    CHECK(!sqlite3_bind_pointer(s, 1, &a, label, release));
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == 41 && sqlite3_column_type(s, 1) == SQLITE_NULL);
    CHECK(sqlite3_column_int64(s, 1) == 0 && sqlite3_column_double(s, 1) == 0.0);
    CHECK(!strcmp((const char *)sqlite3_column_text(s, 2), "null"));
    CHECK(sqlite3_column_int(s, 3) == 41 && sqlite3_column_int(s, 4) == -1 && sqlite3_column_int(s, 5) == -1);
    /* A bound copy drops the pointer. A callback reading the same live column can forward it. */
    check_column(s, 41);
    CHECK(!a.drops);
    CHECK(sqlite3_bind_pointer(s, 1, &active, label, release) == SQLITE_MISUSE && active.drops == 1);
    CHECK(!sqlite3_reset(s) && !a.drops);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 41);
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_reset(s) && !a.drops);
    CHECK(!sqlite3_bind_pointer(s, 1, &b, label, release) && a.drops == 1);
    CHECK(!sqlite3_clear_bindings(s) && b.drops == 1);
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == -1);
    CHECK(!sqlite3_reset(s));
    CHECK(!sqlite3_bind_pointer(s, 1, NULL, label, release));
    CHECK(!sqlite3_finalize(s) && null_drops == 1);
}

static void expressions(void) {
    struct item a = {31, 0}, b = {32, 0};
    sqlite3_stmt *s = prepare("SELECT read_item((SELECT ?1)),read_item(coalesce(?1,echo_item(?2))),"
                              "read_item(ifnull(NULL,?1)),read_item(coalesce(?2,NULL)),subtype(?1)");
    CHECK(!sqlite3_bind_pointer(s, 1, &a, label, release));
    CHECK(!sqlite3_bind_pointer(s, 2, &b, label, release));
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == 31 && sqlite3_column_int(s, 1) == 32);
    CHECK(sqlite3_column_int(s, 2) == 31 && sqlite3_column_int(s, 3) == -1);
    CHECK(sqlite3_column_int(s, 4) == 'p' && !a.drops && !b.drops);
    CHECK(!sqlite3_finalize(s) && a.drops == 1 && b.drops == 1);

    const char *tables[] = {
        "SELECT read_item(x) FROM (SELECT ?1 AS x)",
        "WITH t(x) AS MATERIALIZED (SELECT ?1) SELECT read_item(x) FROM t",
    };
    for (size_t i = 0; i < sizeof tables / sizeof *tables; ++i) {
        struct item v = {33, 0};
        s = prepare(tables[i]);
        CHECK(!sqlite3_bind_pointer(s, 1, &v, label, release));
        CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == -1 && !v.drops);
        CHECK(!sqlite3_finalize(s) && v.drops == 1);
    }
}

static void result_lifetime(struct item *items) {
    sqlite3_stmt *s = prepare("SELECT read_item(echo_item(make_item(0))),read_item(make_item(1))");
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == items[0].number && sqlite3_column_int(s, 1) == items[2].number);
    CHECK(!sqlite3_finalize(s));
    for (int i = 0; i < 3; ++i) CHECK(items[i].drops == 1);
    s = prepare("SELECT make_item(3)");
    CHECK(sqlite3_step(s) == SQLITE_ERROR && !strcmp(sqlite3_errmsg(db), "discard item"));
    CHECK(sqlite3_finalize(s) == SQLITE_ERROR && items[3].drops == 1);
}

static void storage(void) {
    struct item before = {17, 0}, after = {19, 0};
    CHECK(!sqlite3_exec(db, "CREATE TABLE items(v)", NULL, NULL, NULL));
    sqlite3_stmt *s = prepare("INSERT INTO items VALUES(?1) RETURNING read_item(v),v,subtype(v)");
    CHECK(!sqlite3_bind_pointer(s, 1, &before, label, release));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 17);
    CHECK(sqlite3_column_int(s, 2) == 'p');
    /* Expressions see the live value. The buffered output record contains plain NULL. */
    check_column(s, -1);
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_finalize(s) && before.drops == 1);
    /* Reuse the first binding slot. Only the new binding can carry the typed pointer. */
    s = prepare("SELECT read_item(v),read_item(echo_item(?1)),v IS NULL,subtype(v),"
                "subtype(-?1),subtype(+?1) FROM items");
    CHECK(!sqlite3_bind_pointer(s, 1, &after, label, release));
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == -1 && sqlite3_column_int(s, 1) == 19 && sqlite3_column_int(s, 2) == 1);
    CHECK(!sqlite3_column_int(s, 3) && !sqlite3_column_int(s, 4) && sqlite3_column_int(s, 5) == 'p');
    CHECK(!sqlite3_finalize(s) && after.drops == 1);

    struct item order = {21, 0};
    s = prepare("SELECT read_item(?1),?1 FROM items ORDER BY v");
    CHECK(!sqlite3_bind_pointer(s, 1, &order, label, NULL));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 21);
    check_column(s, -1);
    CHECK(!sqlite3_finalize(s));
}

/* SQLite buffers these sources before it evaluates RETURNING. The parameter itself stays live. */
static void staged_inputs(void) {
    const struct {
        const char *sql;
        int rows;
    } queries[] = {
        {"INSERT INTO items VALUES(?1),(?1) RETURNING read_item(v),subtype(v),read_item(?1)", 2},
        {"INSERT INTO items VALUES(echo_item(?1)),((SELECT ?1)) RETURNING read_item(v),subtype(v),read_item(?1)", 2},
        {"INSERT INTO items SELECT ?1 RETURNING read_item(v),subtype(v),read_item(?1)", 1},
    };
    for (size_t i = 0; i < sizeof queries / sizeof *queries; ++i) {
        struct item a = {27, 0};
        sqlite3_stmt *s = prepare(queries[i].sql);
        CHECK(!sqlite3_bind_pointer(s, 1, &a, label, release));
        int rows = 0, rc;
        while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
            CHECK(sqlite3_column_int(s, 0) == -1 && !sqlite3_column_int(s, 1));
            CHECK(sqlite3_column_int(s, 2) == 27 && !a.drops);
            ++rows;
        }
        CHECK(rc == SQLITE_DONE && rows == queries[i].rows);
        CHECK(!sqlite3_finalize(s) && a.drops == 1);
    }
}

int main(void) {
    struct item items[] = {{11, 0}, {12, 0}, {13, 0}, {14, 0}}, last = {55, 0};
    CHECK(sqlite3_open(":memory:", &db) == SQLITE_OK);
    CHECK(!sqlite3_create_function(db, "read_item", 1, SQLITE_UTF8, NULL, read_item, NULL, NULL));
    CHECK(!sqlite3_create_function(db, "get_item", 1, SQLITE_UTF8, &last, get_item, NULL, NULL));
    CHECK(!sqlite3_create_function(db, "make_item", 1, SQLITE_UTF8, items, make_item, NULL, NULL));
    CHECK(!sqlite3_create_function(db, "echo_item", 1, SQLITE_UTF8, NULL, echo_item, NULL, NULL));
    CHECK(!sqlite3_create_function(db, "borrow_column", 0, SQLITE_UTF8, NULL, borrow_column, NULL, NULL));
    bind_lifetime();
    expressions();
    result_lifetime(items);
    storage();
    staged_inputs();
    struct item *out = NULL;
    sqlite3_stmt *s = prepare("SELECT get_item(?1),read_item(?2)");
    CHECK(!sqlite3_bind_pointer(s, 1, &out, "example.item_ptr", NULL));
    CHECK(!sqlite3_bind_pointer(s, 2, &last, label, release));
    CHECK(!sqlite3_close_v2(db) && !last.drops);
    CHECK(sqlite3_step(s) == SQLITE_ROW && out == &last && sqlite3_column_int(s, 1) == 55);
    CHECK(!sqlite3_finalize(s) && last.drops == 1);
    puts("PASS typed pointer arguments, copies, results, ownership and deferred close");
    return 0;
}
