/* The completion interface distinguishes an unfinished token from invalid SQL. */
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

static void inspect(const char *s, sqlite3_int64 want) {
    sqlite3_int64 got = sqlite3_incomplete(s);
    if (got != want) {
        fprintf(stderr, "[%s] expected %lld, got %lld\n", s, (long long)want, (long long)got);
        exit(1);
    }
    CHECK(sqlite3_complete(s) == (want == SQLITE_OK));
    unsigned char buf[512];
    size_t len = strlen(s);
    CHECK(4 + len * 2 <= sizeof buf);
    for (int big = 0; big <= 1; ++big) {
        buf[0] = big ? 0xfe : 0xff;
        buf[1] = big ? 0xff : 0xfe;
        for (size_t i = 0; i <= len; ++i) {
            buf[2 + i * 2 + big] = (unsigned char)s[i];
            buf[3 + i * 2 - big] = 0;
        }
        CHECK(sqlite3_complete16(buf) == (want == SQLITE_OK));
    }
}

int main(void) {
    inspect("", SQLITE_EMPTY);
    inspect(" -- blank\n /* empty */ ", SQLITE_EMPTY);
    inspect(";", SQLITE_OK);
    inspect("SELECT (;", SQLITE_OK);
    inspect("SELECT 1; -- note", ('-' << 16) | SQLITE_ERROR);
    inspect("SELECT 1; -- note\n", SQLITE_OK);
    inspect("/*/", ('/' << 16) | SQLITE_ERROR);
    inspect("SELECT 1; [", (']' << 16) | SQLITE_ERROR);
    inspect("SELECT x'ff", ('\'' << 16) | 0x101);
    inspect("SELECT `x;", ('`' << 16) | 0x101);
    inspect("SELECT \"x;", ('"' << 16) | 0x101);
    inspect("SELECT 1 /*", ('/' << 16) | 0x101);
    inspect("SELECT 'it''s ;', [;], `;`, \";\"; /* ; */", SQLITE_OK);
    inspect("SELECT ((1, '(' /* ) */", 2 * INT64_C(4294967296) + 0x101);
    inspect("SELECT )", -INT64_C(4294967296) + 0x101);
    inspect("EXPLAIN QUERY PLAN Create TEMPORARY TrIgGeR t BEGIN", 0x301);
    inspect("CREATE /* note */ TRIGGER t BEGIN SELECT 'END;';", 0x201);
    inspect("CREATE TRIGGER t BEGIN SELECT 1; END", 0x101);
    inspect("CREATE TRIGGER t BEGIN SELECT 1; END; SELECT 1;", SQLITE_OK);
    inspect("CREATE TRIGGER t BEGIN SELECT 1; [end];", 0x201);
    inspect("CREATE TRIGGER$;", SQLITE_OK);
    CHECK(sqlite3_complete16(u"SELECT '\u6c34\U0001f600';") == 1);
    CHECK(sqlite3_complete16(u"SELECT \u013b") == 0);
    CHECK(sqlite3_complete16(u"CREATE TRIGGER\u0301;") == 1);
    const uint_least16_t pair[] = {'x', 0xd800, 0xdc00, ';', 0};
    const uint_least16_t odd[] = {'x', 0xd800, ';', 0};
    const uint_least16_t last[] = {'x', 0xdfff, 0};
    CHECK(sqlite3_complete16(pair) == 1);
    CHECK(sqlite3_complete16(odd) == 0);
    CHECK(sqlite3_complete16(last) == 0);
    puts("PASS SQL completion, unfinished tokens, trigger suffixes and UTF-16");
    return 0;
}
