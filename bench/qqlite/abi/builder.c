/* Dynamic strings can outlive the connection that supplied their length limit. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

static sqlite3_str *limited(sqlite3 *db) {
    int old = sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 32);
    CHECK(old > 32);
    sqlite3_str *s = sqlite3_str_new(db);
    CHECK(s && sqlite3_limit(db, SQLITE_LIMIT_LENGTH, old) == 32);
    return s;
}

static void produce(sqlite3_context *ctx, int n, sqlite3_value **args) {
    CHECK(n == 2);
    int mode = sqlite3_value_int(args[0]);
    int kind = sqlite3_value_int(args[1]);
    sqlite3_str *s = limited(sqlite3_context_db_handle(ctx));
    if (kind == 1) {
        sqlite3_str_appendall(s, "copy");
        sqlite3_str_appendchar(s, 1, 0);
        sqlite3_str_append(s, "end.", 3);
    }
    if (kind == 2) sqlite3_str_appendchar(s, 32, 'a');
    sqlite3_result_str(ctx, s, mode);
    if (mode == SQLITE_FINISH) return;
    CHECK(sqlite3_str_errcode(s) == (kind == 2 ? SQLITE_TOOBIG : SQLITE_OK));
    if (kind == 1 && mode == SQLITE_COPY) {
        CHECK(sqlite3_str_length(s) == 8);
        sqlite3_str_value(s)[0] = 'x';
    } else {
        CHECK(!sqlite3_str_length(s) && !sqlite3_str_value(s));
    }
    sqlite3_str_reset(s);
    sqlite3_str_appendall(s, "reuse");
    CHECK(sqlite3_str_length(s) == (kind == 2 ? 0 : 5));
    sqlite3_str_free(s);
}

static void results(sqlite3 *db) {
    CHECK(!sqlite3_create_function(db, "produce", 2, SQLITE_UTF8, NULL, produce, NULL, NULL));
    for (int mode = SQLITE_COPY; mode <= SQLITE_FINISH; ++mode) {
        for (int kind = 0; kind <= 2; ++kind) {
            sqlite3_stmt *s = NULL;
            CHECK(!sqlite3_prepare_v2(db, "SELECT produce(?1,?2)", -1, &s, NULL));
            CHECK(!sqlite3_bind_int(s, 1, mode));
            CHECK(!sqlite3_bind_int(s, 2, kind));
            if (kind == 2) {
                CHECK(sqlite3_step(s) == SQLITE_TOOBIG);
                CHECK(sqlite3_finalize(s) == SQLITE_TOOBIG);
                continue;
            }
            CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 0) == SQLITE_TEXT);
            CHECK(sqlite3_column_bytes(s, 0) == (kind ? 8 : 0));
            const unsigned char *p = sqlite3_column_text(s, 0);
            CHECK(p && !memcmp(p, kind ? "copy\0end" : "", kind ? 9 : 1));
            CHECK(!sqlite3_finalize(s));
        }
    }
}

static void compare(void) {
    const char left[] = {'A', 'b', 'c'}, right[] = {'a', 'B', 'd'};
    CHECK(!sqlite3_strnicmp(left, right, 2) && sqlite3_strnicmp(left, right, 3) < 0);
    CHECK(!sqlite3_strnicmp("a", "b", -1));
    CHECK(!sqlite3_stricmp("MaP\xc3\xa9", "map\xc3\xa9"));
    CHECK(sqlite3_stricmp("MaP\xc3\x89", "map\xc3\xa9") < 0);
    CHECK(sqlite3_stricmp("xy", "XYZ") < 0 && sqlite3_stricmp("\xff", "z") > 0);
}

static void allocations(void) {
    CHECK(!sqlite3_malloc(-1) && !sqlite3_malloc64(0) && !sqlite3_msize(NULL));
    unsigned char *p = sqlite3_malloc(19);
    CHECK(p && sqlite3_msize(p) >= 19 && !((uintptr_t)p % 8));
    for (int i = 0; i < 19; ++i) p[i] = (unsigned char)i;
    p = sqlite3_realloc64(p, 9001);
    CHECK(p && sqlite3_msize(p) >= 9001 && p[18] == 18);
    CHECK(!sqlite3_realloc64(p, 1ULL << 34));
    CHECK(sqlite3_msize(p) >= 9001 && p[18] == 18);
    p = sqlite3_realloc(p, 5);
    CHECK(p && sqlite3_msize(p) >= 5 && p[4] == 4);
    CHECK(!sqlite3_realloc(p, -1));
    p = sqlite3_realloc(NULL, 17);
    CHECK(p && !sqlite3_realloc64(p, 0));
    sqlite3_free(NULL);
}

int main(void) {
    allocations();
    compare();
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open(":memory:", &db));
    results(db);
    sqlite3_str *s = limited(db);
    CHECK(!sqlite3_close(db));
    sqlite3_str_appendchar(s, 31, 'a');
    CHECK(sqlite3_str_length(s) == 31);
    sqlite3_str_appendall(s, "b");
    CHECK(sqlite3_str_errcode(s) == SQLITE_TOOBIG && !sqlite3_str_length(s));
    sqlite3_str_reset(s);
    CHECK(sqlite3_str_errcode(s) == SQLITE_TOOBIG && !sqlite3_str_finish(s));

    s = sqlite3_str_new(NULL);
    CHECK(s && !sqlite3_str_value(s));
    sqlite3_str_appendall(s, "abc");
    sqlite3_str_truncate(s, -1);
    sqlite3_str_truncate(s, 9);
    CHECK(sqlite3_str_length(s) == 3);
    sqlite3_str_value(s)[1] = 'Z';
    sqlite3_str_truncate(s, 2);
    sqlite3_str_appendchar(s, 8193, 'x');
    char *p = sqlite3_str_finish(s);
    CHECK(p && sqlite3_msize(p) >= 8196 && !memcmp(p, "aZx", 3) && p[8194] == 'x' && !p[8195]);
    sqlite3_free(p);
    s = sqlite3_str_new(NULL);
    sqlite3_str_appendall(s, "to remove");
    sqlite3_str_truncate(s, 0);
    CHECK(!sqlite3_str_value(s));
    p = sqlite3_str_finish(s);
    CHECK(p && !*p);
    sqlite3_free(p);
    puts("PASS dynamic strings, byte comparisons, length limits and callback ownership");
    return 0;
}
