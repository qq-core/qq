/* Use only live filenames and their database, rollback journal and WAL views. */
#include <sqlite3.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

static void same(const char *actual, const char *expected) {
    CHECK(actual && !strcmp(actual, expected));
}

static sqlite3_filename copied(void) {
    char db[] = "d/encoded%2Fname", journal[] = "other.journal", wal[] = "wal/Δ";
    char key[] = "mode", value[] = "first";
    const char *pairs[] = {key, value, "MODE", "second", "mode", "third", "empty", "", "count", "+42", "flag", "YeS"};
    sqlite3_filename name = sqlite3_create_filename(db, journal, wal, 6, pairs);
    CHECK(name);
    db[0] = journal[0] = wal[0] = key[0] = value[0] = '!';
    return name;
}

static void views(void) {
    sqlite3_filename db = copied();
    const char *names[] = {db, sqlite3_filename_journal(db), sqlite3_filename_wal(db)};
    const char *keys[] = {"mode", "MODE", "mode", "empty", "count", "flag"};
    for (int i = 0; i < 3; ++i) {
        sqlite3_filename f = names[i];
        CHECK(f);
        same(sqlite3_filename_database(f), "d/encoded%2Fname");
        same(sqlite3_filename_journal(f), "other.journal");
        same(sqlite3_filename_wal(f), "wal/Δ");
        for (int j = 0; j < 6; ++j) same(sqlite3_uri_key(f, j), keys[j]);
        CHECK(!sqlite3_uri_key(f, -1) && !sqlite3_uri_key(f, 6) && !sqlite3_uri_key(f, INT_MAX));
        same(sqlite3_uri_parameter(f, "mode"), "first");
        same(sqlite3_uri_parameter(f, "MODE"), "second");
        same(sqlite3_uri_parameter(f, "empty"), "");
        CHECK(!sqlite3_uri_parameter(f, "Mode"));
        CHECK(sqlite3_uri_boolean(f, "flag", 0) == 1);
        CHECK(sqlite3_uri_int64(f, "count", -1) == 42);
        CHECK(sqlite3_uri_int64(f, "missing", INT64_MIN) == INT64_MIN);
    }
    const char *key = sqlite3_uri_key(names[1], 5);
    const char *value = sqlite3_uri_parameter(names[2], key);
    sqlite3_filename copy = sqlite3_create_filename(db, names[1], names[2], 1, (const char *[]){key, value});
    CHECK(copy);
    sqlite3_free_filename(db);
    same(sqlite3_filename_wal(copy), "wal/Δ");
    same(sqlite3_uri_parameter(copy, "flag"), "YeS");
    sqlite3_free_filename(copy);
}

static void numbers(void) {
    const sqlite3_int64 other = INT64_C(4294967297);
    const struct {
        const char *value;
        int zero, one;
        sqlite3_int64 number;
    } tests[] = {
        {"", 0, 1, other}, {"oN", 1, 1, other}, {"NO", 0, 0, other}, {"FaLsE", 0, 0, other},
        {"TRUE ", 0, 1, other}, {"0x7f", 1, 1, 127}, {"0XFFFFFFFFFFFFFFFF", 0, 0, -1},
        {"0x10000000000000000", 0, 0, other}, {"0x2z", 1, 1, other}, {"-0x2", 0, 1, other},
        {"12px", 1, 1, other}, {"0.3", 0, 0, other}, {" 42\t", 0, 1, 42}, {" +17 ", 0, 1, 17},
        {"-9223372036854775808", 0, 1, INT64_MIN}, {"-9223372036854775809", 0, 1, other},
        {"9223372036854775807", 0, 0, INT64_MAX}, {"9223372036854775808", 0, 0, other},
        {"\v23", 0, 1, other}, {"23\v", 1, 1, 23}, {"0X", 0, 0, 0}, {"0x80000000", 0, 0, 2147483648LL},
        {"256", 1, 1, 256}, {"257", 1, 1, 257}, {"000000000000000000000000001", 1, 1, 1},
    };
    for (size_t i = 0; i < sizeof tests / sizeof *tests; ++i) {
        const char *pairs[] = {"arg", tests[i].value};
        sqlite3_filename f = sqlite3_create_filename("x", "", "", 1, pairs);
        CHECK(f);
        CHECK(sqlite3_uri_int64(f, "arg", other) == tests[i].number);
        CHECK(sqlite3_uri_boolean(f, "arg", 0) == tests[i].zero);
        CHECK(sqlite3_uri_boolean(f, "arg", 1) == tests[i].one);
        sqlite3_free_filename(f);
    }
}

int main(void) {
    views();
    numbers();
    sqlite3_filename f = sqlite3_create_filename("", "", "", 0, NULL);
    CHECK(f);
    same(sqlite3_filename_database(f), "");
    same(sqlite3_filename_journal(f), "");
    same(sqlite3_filename_wal(f), "");
    CHECK(!sqlite3_uri_key(f, 0) && !sqlite3_uri_parameter(f, "mode"));
    sqlite3_free_filename(f);
    sqlite3_free_filename(NULL);
    CHECK(!sqlite3_uri_parameter(NULL, "k") && sqlite3_uri_boolean(NULL, "k", 1) == 1);
    puts("PASS filename ownership, URI order, aliases, empty strings and integer limits");
    return 0;
}
