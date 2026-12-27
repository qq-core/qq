/* The SQLite C functions distinguish a prefix mismatch from an exhausted wildcard search. */
#include <sqlite3.h>
#include <stdio.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #expr); return 1; \
} } while (0)

int main(void) {
    CHECK(sqlite3_strglob(NULL, NULL) == 0 && sqlite3_strlike(NULL, NULL, 0) == 0);
    CHECK(sqlite3_strglob(NULL, "") == 1 && sqlite3_strlike("%", NULL, 0) == 1);
    CHECK(sqlite3_strlike("a%z", "x", 0) == 1);
    CHECK(sqlite3_strlike("a%z", "A", 0) == 2);
    CHECK(sqlite3_strlike("a%z", "AxZ", 0) == 0);
    CHECK(sqlite3_strlike("A_\0b", "a界\0c", 0) == 0);
    CHECK(sqlite3_strlike("Å", "å", 0) == 1);
    CHECK(sqlite3_strlike("!%_!!", "%é!", '!') == 0);
    CHECK(sqlite3_strlike("界_", "_", 0x754c) == 0);
    CHECK(sqlite3_strlike("😃_", "_", 0x1f603) == 0);
    CHECK(sqlite3_strlike("!", "", '!') == 1);
    CHECK(sqlite3_strlike("%!", "a", '!') == 2);
    CHECK(sqlite3_strlike("%", "abc", '%') == 0);
    CHECK(sqlite3_strlike("_", "x", '_') == 1);
    CHECK(sqlite3_strlike("%_", "x", '_') == 0);
    CHECK(sqlite3_strlike("%__", "x", '_') == 2);
    CHECK(sqlite3_strglob("a*z", "Axz") == 1);
    CHECK(sqlite3_strglob("x*[a-z]", "x9") == 2);
    CHECK(sqlite3_strglob("*[a-z][^0-9]?", "5g界x") == 0);
    CHECK(sqlite3_strglob("[]-z]", "-") == 0 && sqlite3_strglob("[]-z]", "^") == 1);
    CHECK(sqlite3_strglob("*[abc", "abc") == 2);
    CHECK(sqlite3_strlike("_", "\xc3\x80\x80", 0) == 0);
    CHECK(sqlite3_strglob("?", "\x80\x80") == 1);
    CHECK(sqlite3_strlike("\xc0\x80", "\xef\xbf\xbd", 0) == 0);
    CHECK(sqlite3_strglob("[\xed\xa0\x80]", "\xef\xbf\xbd") == 0);
    CHECK(sqlite3_strglob("[\xef\xbf\xbe]", "\xef\xbf\xbd") == 1);
    static char large[65540];
    memset(large, 'q', sizeof large - 1);
    CHECK(sqlite3_strlike(large, large, 0) == 0);
    large[0] = '*';
    CHECK(sqlite3_strglob(large, large + 1) == 0);
    puts("PASS LIKE and GLOB return codes, escapes, classes, malformed UTF-8 and long patterns");
    return 0;
}
