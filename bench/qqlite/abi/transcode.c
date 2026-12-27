/* Read a converted value before requesting a different encoding. Copies have independent storage. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

static const unsigned char utf8[] = {'a', 0, 0xe6, 0xb0, 0xb4, 'b'};
static const unsigned char be[] = {0, 'a', 0, 0, 0x6c, 0x34, 0, 'b'};
static const unsigned char le[] = {'a', 0, 0, 0, 0x34, 0x6c, 'b', 0};

static void binary(sqlite3_value *v, const void *want, int size) {
    const void *p = sqlite3_value_blob(v);
    CHECK(sqlite3_value_bytes(v) == size && p && !memcmp(p, want, (size_t)size));
}

static void convert(sqlite3_context *ctx, int n, sqlite3_value **args) {
    CHECK(n == 1 && sqlite3_value_type(args[0]) == SQLITE_TEXT);
    sqlite3_value *v = args[0];
    CHECK(sqlite3_value_encoding(v) == SQLITE_UTF8);
    const void *p = sqlite3_value_text16be(v);
    CHECK(sqlite3_value_bytes16(v) == (int)sizeof be && p && !memcmp(p, be, sizeof be));
    CHECK(sqlite3_value_encoding(v) == SQLITE_UTF16BE);
    sqlite3_value *copy = sqlite3_value_dup(v);
    CHECK(copy && sqlite3_value_encoding(copy) == SQLITE_UTF16BE);
    CHECK(sqlite3_value_bytes(v) == (int)sizeof utf8);
    CHECK(sqlite3_value_encoding(v) == SQLITE_UTF8);
    binary(copy, be, sizeof be);
    p = sqlite3_value_text16le(copy);
    CHECK(sqlite3_value_bytes16(copy) == (int)sizeof le && p && !memcmp(p, le, sizeof le));
    CHECK(sqlite3_value_encoding(copy) == SQLITE_UTF16LE);
    binary(copy, le, sizeof le);
    p = sqlite3_value_text(copy);
    CHECK(sqlite3_value_bytes(copy) == (int)sizeof utf8 && p && !memcmp(p, utf8, sizeof utf8));
    CHECK(sqlite3_value_encoding(copy) == SQLITE_UTF8);
    binary(copy, utf8, sizeof utf8);
    sqlite3_result_value(ctx, copy);
    sqlite3_value_free(copy);
}

int main(void) {
    sqlite3 *db = NULL;
    sqlite3_stmt *s = NULL;
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!sqlite3_create_function(db, "convert", 1, SQLITE_UTF8, NULL, convert, NULL, NULL));
    CHECK(!sqlite3_prepare_v2(db, "SELECT convert(?1),?1,x'41424344','',NULL", -1, &s, NULL));
    CHECK(!sqlite3_bind_text(s, 1, (const char *)utf8, sizeof utf8, SQLITE_STATIC));
    const uint_least16_t native[] = {'a', 0, 0x6c34, 'b'};
    for (int i = 0; i < 3; ++i) {
        CHECK(sqlite3_step(s) == SQLITE_ROW);
        const void *p = sqlite3_column_text(s, 0);
        CHECK(sqlite3_column_bytes(s, 0) == (int)sizeof utf8 && p && !memcmp(p, utf8, sizeof utf8));
        p = sqlite3_column_text16(s, 1);
        CHECK(sqlite3_column_bytes16(s, 1) == (int)sizeof native && p && !memcmp(p, native, sizeof native));
        p = sqlite3_column_blob(s, 1);
        CHECK(sqlite3_column_bytes(s, 1) == (int)sizeof native && p && !memcmp(p, native, sizeof native));
        CHECK(sqlite3_column_bytes16(s, 2) == 4 && sqlite3_column_text16(s, 2));
        CHECK(sqlite3_column_bytes16(s, 2) == 8);
        CHECK(sqlite3_column_text16(s, 3) && !sqlite3_column_blob(s, 3));
        CHECK(!sqlite3_column_text16(s, 4) && !sqlite3_column_bytes16(s, 4));
        CHECK(!sqlite3_reset(s));
    }
    CHECK(!sqlite3_finalize(s));
    CHECK(!sqlite3_close(db));
    puts("PASS independent value encodings, byte lengths, embedded NULs and row resets");
    return 0;
}
