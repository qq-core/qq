/* An encoded callback follows the database's text encoding. All registered owners still retire. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "%d: %s\n", __LINE__, #x); exit(1); } } while (0)

struct variant {
    int encoding, calls, drops;
};

static void destroy(void *user) {
    struct variant *v = user;
    CHECK(v && !v->drops);
    ++v->drops;
}

static void function(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct variant *v = sqlite3_user_data(ctx);
    CHECK(v && !v->drops && argc == 1 && sqlite3_value_type(argv[0]) == SQLITE_TEXT);
    const unsigned char *text = sqlite3_value_text(argv[0]);
    CHECK(text && sqlite3_value_bytes(argv[0]) == 1 && text[0] == 'a');
    ++v->calls;
    sqlite3_result_int(ctx, v->encoding);
}

static int compare(void *user, int an, const void *a, int bn, const void *b) {
    struct variant *v = user;
    CHECK(v && !v->drops);
    const unsigned char *left = a, *right = b;
    int first = v->encoding == SQLITE_UTF16BE;
    int width = v->encoding == SQLITE_UTF8 ? 1 : 2;
    CHECK(an == width && bn == width && left[first] == 'a' && right[first] == 'z');
    if (width == 2) CHECK(!left[!first] && !right[!first]);
    ++v->calls;
    return v->encoding == SQLITE_UTF16BE ? -1 : 1;
}

static void install(sqlite3 *db, struct variant scalar[3], struct variant order[3]) {
    for (int enc = SQLITE_UTF8; enc <= SQLITE_UTF16BE; ++enc) {
        struct variant *f = &scalar[enc - 1], *c = &order[enc - 1];
        f->encoding = c->encoding = enc;
        CHECK(!sqlite3_create_function_v2(db, "variant", 1, enc, f, function, NULL, NULL, destroy));
        CHECK(!sqlite3_create_collation_v2(db, "variant", enc, c, compare, destroy));
    }
}

static void verify(sqlite3 *db, int expected, const char *encoding) {
    sqlite3_stmt *stmt = NULL;
    CHECK(!sqlite3_prepare_v2(db, "PRAGMA encoding", -1, &stmt, NULL) && stmt);
    CHECK(sqlite3_step(stmt) == SQLITE_ROW);
    const unsigned char *got = sqlite3_column_text(stmt, 0);
    CHECK(got && !strcmp((const char *)got, encoding));
    CHECK(sqlite3_step(stmt) == SQLITE_DONE && !sqlite3_finalize(stmt));
    CHECK(!sqlite3_prepare_v2(db, "SELECT variant(word), word COLLATE variant < 'z' FROM words", -1, &stmt, NULL));
    CHECK(stmt && sqlite3_step(stmt) == SQLITE_ROW);
    CHECK(sqlite3_column_int(stmt, 0) == expected);
    CHECK(sqlite3_column_int(stmt, 1) == (expected == SQLITE_UTF16BE));
    CHECK(sqlite3_step(stmt) == SQLITE_DONE && !sqlite3_finalize(stmt));
}

static void memory(const char *setting, int expected, int early, int wide) {
    static const char *const encodings[] = {"UTF-8", "UTF-16le", "UTF-16be"};
    const uint16_t name[] = {':', 'm', 'e', 'm', 'o', 'r', 'y', ':', 0};
    struct variant scalar[3] = {{0}}, order[3] = {{0}};
    sqlite3 *db = NULL;
    if (wide) CHECK(!sqlite3_open16(name, &db));
    else CHECK(!sqlite3_open(":memory:", &db));
    if (early) install(db, scalar, order);
    if (setting) CHECK(!sqlite3_exec(db, setting, NULL, NULL, NULL));
    CHECK(!sqlite3_exec(db, "CREATE TABLE words(word TEXT); INSERT INTO words VALUES('a')", NULL, NULL, NULL));
    if (!early) install(db, scalar, order);
    verify(db, expected, encodings[expected - 1]);
    for (int i = 0; i < 3; ++i) {
        CHECK(scalar[i].calls == (i + 1 == expected) && order[i].calls == (i + 1 == expected));
        CHECK(!scalar[i].drops && !order[i].drops);
    }
    CHECK(!sqlite3_close(db));
    for (int i = 0; i < 3; ++i) CHECK(scalar[i].drops == 1 && order[i].drops == 1);
}

int main(void) {
    const uint16_t one = 1;
    int native = *(const unsigned char *)&one ? SQLITE_UTF16LE : SQLITE_UTF16BE;
    memory(NULL, SQLITE_UTF8, 1, 0);
    memory("PRAGMA encoding='UTF-16le'", SQLITE_UTF16LE, 0, 0);
    memory("PRAGMA encoding='UTF-16be'", SQLITE_UTF16BE, 1, 0);
    memory(NULL, native, 1, 1);
    puts("PASS encoded function and collation selection and cleanup");
    return 0;
}
