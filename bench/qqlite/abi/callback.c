/* Run the same callback client against SQLite and the C provider. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures;

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #expr); ++failures; \
} } while (0)
#define REQUIRE(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d cannot continue %s\n", __FILE__, __LINE__, #expr); exit(1); \
} } while (0)

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &s, NULL);
    if (rc) fprintf(stderr, "%s => %d %s\n", sql, rc, sqlite3_errmsg(db));
    REQUIRE(rc == SQLITE_OK && s);
    return s;
}

static int same(const unsigned char *value, const char *expected) {
    return value && !strcmp((const char *)value, expected);
}

struct slot { int calls, drops; };

static void release(void *p) {
    struct slot *s = p;
    CHECK(++s->drops == 1);
}

static void identity(sqlite3_context *ctx, int n, sqlite3_value **args) {
    struct slot *s = sqlite3_user_data(ctx);
    REQUIRE(n == 1 && s);
    CHECK(!s->drops);
    ++s->calls;
    sqlite3_result_value(ctx, args[0]);
}

/* One equivalence class gives identical ordering for every encoding. */
static int equal(void *p, int na, const void *a, int nb, const void *b) {
    struct slot *s = p;
    CHECK(!s->drops);
    ++s->calls;
    (void)na;
    (void)nb;
    (void)a;
    (void)b;
    return 0;
}

static void check_encodings(sqlite3 *db) {
    struct slot f8 = {0}, f16 = {0}, c8 = {0}, c16 = {0};
    REQUIRE(!sqlite3_create_function_v2(db, "pick", 1, SQLITE_UTF8, &f8, identity, NULL, NULL, release));
    REQUIRE(!sqlite3_create_function_v2(db, "PICK", 1, SQLITE_UTF16LE, &f16, identity, NULL, NULL, release));
    REQUIRE(!sqlite3_create_collation_v2(db, "grouped", SQLITE_UTF8, &c8, equal, release));
    REQUIRE(!sqlite3_create_collation_v2(db, "GROUPED", SQLITE_UTF16LE, &c16, equal, release));
    CHECK(!f8.drops && !f16.drops);
    CHECK(!c8.drops && !c16.drops);
    sqlite3_stmt *s = prepare(db, "SELECT pick('x'), 'a' = 'b' COLLATE grouped");
    REQUIRE(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 1) == 1);
    CHECK(f8.calls && !f16.calls);
    CHECK(c8.calls && !c16.calls);
    CHECK(!sqlite3_finalize(s));
    REQUIRE(!sqlite3_create_function(db, "pick", 1, SQLITE_UTF16LE, NULL, NULL, NULL, NULL));
    REQUIRE(!sqlite3_create_collation(db, "grouped", SQLITE_UTF16LE, NULL, NULL));
    CHECK(!f8.drops && f16.drops == 1);
    CHECK(!c8.drops && c16.drops == 1);
    REQUIRE(!sqlite3_create_function(db, "pick", 1, SQLITE_UTF8, NULL, NULL, NULL, NULL));
    REQUIRE(!sqlite3_create_collation(db, "grouped", SQLITE_UTF8, NULL, NULL));
    CHECK(f8.drops == 1 && c8.drops == 1);
}

/* Replacing one slot of an ANY callback keeps the shared application state alive. */
static void check_any(sqlite3 *db) {
    struct slot any = {0}, utf8 = {0}, little = {0}, big = {0};
    REQUIRE(!sqlite3_create_function_v2(db, "pick", 1, SQLITE_ANY, &any, identity, NULL, NULL, release));
    REQUIRE(!sqlite3_create_function_v2(db, "pick", 1, SQLITE_UTF8, &utf8, identity, NULL, NULL, release));
    REQUIRE(!sqlite3_create_function_v2(db, "pick", 1, SQLITE_UTF16LE, &little, identity, NULL, NULL, release));
    CHECK(!any.drops && !utf8.drops && !little.drops);
    sqlite3_stmt *s = prepare(db, "SELECT pick(5)");
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == 5);
    CHECK(utf8.calls == 1 && !any.calls && !little.calls);
    CHECK(!sqlite3_finalize(s));
    REQUIRE(!sqlite3_create_function_v2(db, "pick", 1, SQLITE_UTF16BE, &big, identity, NULL, NULL, release));
    CHECK(any.drops == 1 && !utf8.drops && !little.drops && !big.drops);
    REQUIRE(!sqlite3_create_function(db, "pick", 1, SQLITE_ANY, NULL, NULL, NULL, NULL));
    CHECK(utf8.drops == 1 && little.drops == 1 && big.drops == 1);
}

struct payload { char text[8]; int *drops; };

static void dispose(void *p) {
    struct payload *value = p;
    ++*value->drops;
    free(value);
}

static void publish(sqlite3_context *ctx, const char *word, int *drops) {
    struct payload *value = malloc(sizeof *value);
    REQUIRE(value && strlen(word) < sizeof value->text);
    value->drops = drops;
    strcpy(value->text, word);
    sqlite3_result_text(ctx, value->text, (int)strlen(word), dispose);
}

struct nested {
    sqlite3 *db;
    sqlite3_stmt *outer;
    struct slot registered[17];
    int inner_drops, outer_drops;
};

static void nested_call(sqlite3_context *ctx, int n, sqlite3_value **args) {
    struct nested *state = sqlite3_user_data(ctx);
    REQUIRE(n == 1 && state && sqlite3_context_db_handle(ctx) == state->db);
    CHECK(sqlite3_stmt_busy(state->outer));
    CHECK(sqlite3_value_int(args[0]) == 71);
    publish(ctx, "inside", &state->inner_drops);
    for (int i = 0; i < 17; ++i) {
        char name[24];
        snprintf(name, sizeof name, "registered_%d", i);
        struct slot *app = &state->registered[i];
        REQUIRE(!sqlite3_create_function_v2(state->db, name, 1, SQLITE_UTF8, app, identity, NULL, NULL, release));
    }
    sqlite3_stmt *third = prepare(state->db, "SELECT registered_16(?1)");
    REQUIRE(!sqlite3_bind_value(third, 1, args[0]));
    REQUIRE(sqlite3_step(third) == SQLITE_ROW);
    CHECK(sqlite3_column_int(third, 0) == 71 && state->registered[16].calls == 1);
    CHECK(!sqlite3_finalize(third));
}

static void outer_call(sqlite3_context *ctx, int n, sqlite3_value **args) {
    struct nested *state = sqlite3_user_data(ctx);
    REQUIRE(n == 1 && state && sqlite3_context_db_handle(ctx) == state->db);
    publish(ctx, "outside", &state->outer_drops);
    sqlite3_stmt *s = prepare(state->db, "SELECT nested_call(?1)");
    REQUIRE(!sqlite3_bind_value(s, 1, args[0]));
    REQUIRE(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_type(s, 0) == SQLITE_TEXT);
    CHECK(same(sqlite3_column_text(s, 0), "inside"));
    CHECK(!sqlite3_finalize(s) && state->inner_drops == 1);
    CHECK(sqlite3_value_int(args[0]) == 71);
}

static void check_nesting(void) {
    struct nested state = {0};
    REQUIRE(!sqlite3_open(":memory:", &state.db));
    REQUIRE(!sqlite3_create_function(state.db, "outer_call", 1, SQLITE_UTF8, &state, outer_call, NULL, NULL));
    REQUIRE(!sqlite3_create_function(state.db, "nested_call", 1, SQLITE_UTF8, &state, nested_call, NULL, NULL));
    state.outer = prepare(state.db, "SELECT outer_call(71)");
    REQUIRE(sqlite3_step(state.outer) == SQLITE_ROW);
    CHECK(sqlite3_column_type(state.outer, 0) == SQLITE_TEXT);
    CHECK(same(sqlite3_column_text(state.outer, 0), "outside"));
    CHECK(!sqlite3_finalize(state.outer));
    CHECK(state.inner_drops == 1 && state.outer_drops == 1);
    REQUIRE(!sqlite3_close(state.db));
    for (int i = 0; i < 17; ++i) CHECK(state.registered[i].drops == 1);
}

static void saved_result(sqlite3_context *ctx, int n, sqlite3_value **args) {
    REQUIRE(!n);
    (void)args;
    sqlite3_result_value(ctx, sqlite3_user_data(ctx));
}

static void check_copied_limits(sqlite3 *db, int blob) {
    char data[66];
    memset(data, 'a', 65);
    data[65] = 0;
    sqlite3_stmt *s = prepare(db, "SELECT ?1");
    if (blob) REQUIRE(!sqlite3_bind_blob(s, 1, data, 65, SQLITE_TRANSIENT));
    else REQUIRE(!sqlite3_bind_text(s, 1, data, 65, SQLITE_TRANSIENT));
    REQUIRE(sqlite3_step(s) == SQLITE_ROW);
    sqlite3_value *v = sqlite3_value_dup(sqlite3_column_value(s, 0));
    REQUIRE(v && !sqlite3_finalize(s));
    REQUIRE(!sqlite3_create_function(db, "saved_result", 0, SQLITE_UTF8, v, saved_result, NULL, NULL));
    s = prepare(db, "SELECT ?1");
    sqlite3_stmt *f = prepare(db, "SELECT saved_result()");
    int old = sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 64);
    REQUIRE(!sqlite3_bind_int(s, 1, 11));
    CHECK(sqlite3_bind_value(s, 1, v) == SQLITE_TOOBIG);
    CHECK(sqlite3_errcode(db) == SQLITE_TOOBIG);
    REQUIRE(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_type(s, 0) == SQLITE_NULL);
    CHECK(!sqlite3_finalize(s));
    CHECK(sqlite3_step(f) == SQLITE_TOOBIG);
    CHECK(sqlite3_finalize(f) == SQLITE_TOOBIG);
    CHECK(sqlite3_limit(db, SQLITE_LIMIT_LENGTH, old) == 64);
    REQUIRE(!sqlite3_create_function(db, "saved_result", 0, SQLITE_UTF8, NULL, NULL, NULL, NULL));
    sqlite3_value_free(v);
}

struct owner { int results, drops; };

static void release_owner(void *p) {
    struct owner *s = p;
    CHECK(s->results == 1 && !s->drops);
    ++s->drops;
}

static void temporary(sqlite3_context *ctx, int n, sqlite3_value **args) {
    struct owner *owner = sqlite3_user_data(ctx);
    REQUIRE(!n && !owner->drops);
    (void)args;
    publish(ctx, "tmp", &owner->results);
}

static void reject(sqlite3_context *ctx, int n, sqlite3_value **args) {
    REQUIRE(n == 1 && sqlite3_value_type(args[0]) == SQLITE_TEXT);
    CHECK(same(sqlite3_value_text(args[0]), "tmp"));
    sqlite3_result_error(ctx, "rejected", -1);
}

/* A consumed result must be released even if its caller fails before returning a row. */
static void check_unwind(sqlite3 *db) {
    struct owner owner = {0};
    REQUIRE(!sqlite3_create_function_v2(db, "make_tmp", 0, SQLITE_UTF8, &owner, temporary, NULL, NULL, release_owner));
    REQUIRE(!sqlite3_create_function(db, "reject", 1, SQLITE_UTF8, NULL, reject, NULL, NULL));
    sqlite3_stmt *s = prepare(db, "SELECT reject(make_tmp())");
    CHECK(sqlite3_step(s) == SQLITE_ERROR);
    CHECK(!strcmp(sqlite3_errmsg(db), "rejected"));
    CHECK(sqlite3_finalize(s) == SQLITE_ERROR);
    CHECK(owner.results == 1 && !owner.drops);
    REQUIRE(!sqlite3_create_function(db, "make_tmp", 0, SQLITE_UTF8, NULL, NULL, NULL, NULL));
    CHECK(owner.drops == 1);
}

static void raise_error(sqlite3_context *ctx, int n, sqlite3_value **args) {
    REQUIRE(n == 1);
    uint16_t text[] = {0x65e5, 0x03bb, '!'};
    switch (sqlite3_value_int(args[0])) {
        case 0: sqlite3_result_error_nomem(ctx); break;
        case 1: sqlite3_result_error_toobig(ctx); break;
        case 2:
            sqlite3_result_error_toobig(ctx);
            sqlite3_result_error16(ctx, text, 4);
            break;
        case 3: sqlite3_result_error(ctx, "", 0); break;
        case 4:
            sqlite3_result_error(ctx, "callback constraint", -1);
            sqlite3_result_error_code(ctx, SQLITE_CONSTRAINT_FUNCTION);
            break;
        case 5:
            sqlite3_result_error_code(ctx, SQLITE_CONSTRAINT_FUNCTION);
            sqlite3_result_error16(ctx, text, 4);
            break;
        case 6:
            sqlite3_result_error_nomem(ctx);
            sqlite3_result_error(ctx, "ignored", -1);
            break;
        case 7: sqlite3_result_error_code(ctx, SQLITE_CONSTRAINT_FUNCTION); break;
        default: REQUIRE(0);
    }
    memset(text, 0, sizeof text);
}

static void expect_error(sqlite3 *db, sqlite3_stmt *s, int code, const char *message) {
    CHECK(sqlite3_step(s) == code);
    CHECK(sqlite3_errcode(db) == code);
    if (strcmp(sqlite3_errmsg(db), message)) {
        fprintf(stderr, "code %d expected '%s', got '%s'\n", code, message, sqlite3_errmsg(db));
    }
    CHECK(!strcmp(sqlite3_errmsg(db), message));
    CHECK(sqlite3_reset(s) == code);
    CHECK(!strcmp(sqlite3_errmsg(db), message));
}

/* The inner failure is handled. abs() in the calling statement must report its own error. */
static void recover(sqlite3_context *ctx, int n, sqlite3_value **args) {
    REQUIRE(!n);
    (void)args;
    sqlite3 *db = sqlite3_context_db_handle(ctx);
    sqlite3_stmt *s = prepare(db, "SELECT raise_error(1)");
    REQUIRE(sqlite3_step(s) == SQLITE_TOOBIG);
    REQUIRE(sqlite3_finalize(s) == SQLITE_TOOBIG);
    sqlite3_result_int64(ctx, INT64_MIN);
}

static void check_errors(sqlite3 *db) {
    const char utf8[] = "\xe6\x97\xa5\xce\xbb";
    REQUIRE(!sqlite3_create_function(db, "raise_error", 1, SQLITE_UTF8, NULL, raise_error, NULL, NULL));
    REQUIRE(!sqlite3_create_function(db, "recover", 0, SQLITE_UTF8, NULL, recover, NULL, NULL));
    sqlite3_stmt *s = prepare(db, "SELECT raise_error(?1)");
    REQUIRE(!sqlite3_bind_int(s, 1, 0));
    expect_error(db, s, SQLITE_NOMEM, "out of memory");
    REQUIRE(!sqlite3_bind_int(s, 1, 1));
    expect_error(db, s, SQLITE_TOOBIG, "string or blob too big");
    REQUIRE(!sqlite3_bind_int(s, 1, 2));
    expect_error(db, s, SQLITE_ERROR, utf8);
    REQUIRE(!sqlite3_bind_int(s, 1, 3));
    expect_error(db, s, SQLITE_ERROR, "");
    REQUIRE(!sqlite3_bind_int(s, 1, 4));
    expect_error(db, s, SQLITE_CONSTRAINT, "callback constraint");
    CHECK(sqlite3_extended_errcode(db) == SQLITE_CONSTRAINT_FUNCTION);
    REQUIRE(!sqlite3_extended_result_codes(db, 1));
    expect_error(db, s, SQLITE_CONSTRAINT_FUNCTION, "callback constraint");
    CHECK(sqlite3_extended_errcode(db) == SQLITE_CONSTRAINT_FUNCTION);
    REQUIRE(!sqlite3_bind_int(s, 1, 5));
    expect_error(db, s, SQLITE_ERROR, utf8);
    CHECK(sqlite3_extended_errcode(db) == SQLITE_ERROR);
    REQUIRE(!sqlite3_bind_int(s, 1, 6));
    expect_error(db, s, SQLITE_NOMEM, "out of memory");
    REQUIRE(!sqlite3_bind_int(s, 1, 7));
    expect_error(db, s, SQLITE_CONSTRAINT_FUNCTION, "constraint failed");
    REQUIRE(!sqlite3_extended_result_codes(db, 0));
    CHECK(!sqlite3_finalize(s));
    s = prepare(db, "SELECT abs(recover())");
    expect_error(db, s, SQLITE_ERROR, "integer overflow");
    CHECK(!sqlite3_finalize(s));
}

static void check_default_mask(void) {
    sqlite3 *db = NULL;
    int flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_EXRESCODE;
    REQUIRE(!sqlite3_open_v2(":memory:", &db, flags, NULL));
    REQUIRE(!sqlite3_create_function(db, "raise_error", 1, SQLITE_UTF8, NULL, raise_error, NULL, NULL));
    sqlite3_stmt *s = prepare(db, "SELECT raise_error(4)");
    CHECK(sqlite3_step(s) == SQLITE_CONSTRAINT_FUNCTION);
    CHECK(sqlite3_extended_errcode(db) == SQLITE_CONSTRAINT_FUNCTION);
    REQUIRE(!sqlite3_extended_result_codes(db, 0));
    CHECK(sqlite3_reset(s) == SQLITE_CONSTRAINT);
    CHECK(sqlite3_errcode(db) == SQLITE_CONSTRAINT);
    CHECK(sqlite3_extended_errcode(db) == SQLITE_CONSTRAINT_FUNCTION);
    CHECK(sqlite3_step(s) == SQLITE_CONSTRAINT);
    REQUIRE(!sqlite3_extended_result_codes(db, 1));
    CHECK(sqlite3_finalize(s) == SQLITE_CONSTRAINT_FUNCTION);
    CHECK(!strcmp(sqlite3_errmsg(db), "callback constraint"));
    REQUIRE(!sqlite3_close(db));
}

int main(void) {
    sqlite3 *db = NULL;
    REQUIRE(!sqlite3_open(":memory:", &db));
    check_nesting();
    check_encodings(db);
    check_any(db);
    check_copied_limits(db, 0);
    check_copied_limits(db, 1);
    check_unwind(db);
    check_errors(db);
    check_default_mask();
    REQUIRE(!sqlite3_close(db));
    if (failures) {
        fprintf(stderr, "%d callback checks failed\n", failures);
        return 1;
    }
    puts("PASS nested callbacks, registration lifetimes, copied values and error propagation");
    return 0;
}
