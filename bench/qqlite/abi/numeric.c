/* Numeric affinity on protected values, before and after their original row expires. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define REQUIRE(expr) do { if (!(expr)) { \
    fprintf(stderr, "line %d failed %s\n", __LINE__, #expr); exit(1); \
} } while (0)

struct sample {
    const char *input;
    int size;
    int type;
    const char *text;
};

#define SAMPLE(s, type, expected) {s, (int)sizeof(s) - 1, type, expected}
static const struct sample samples[] = {
    SAMPLE("  +007  ", SQLITE_INTEGER, "7"),
    SAMPLE("-00", SQLITE_INTEGER, "0"),
    SAMPLE("-9223372036854775808", SQLITE_INTEGER, "-9223372036854775808"),
    SAMPLE("9223372036854775807", SQLITE_INTEGER, "9223372036854775807"),
    SAMPLE("9223372036854775808", SQLITE_FLOAT, "9.2233720368547758e+18"),
    SAMPLE("12\0yz", SQLITE_INTEGER, "12"),
    SAMPLE("7e0", SQLITE_FLOAT, "7.0"),
    SAMPLE("7.", SQLITE_FLOAT, "7.0"),
    SAMPLE("-.5", SQLITE_FLOAT, "-0.5"),
    SAMPLE(" 7.0\t", SQLITE_FLOAT, "7.0"),
    SAMPLE("1e999", SQLITE_FLOAT, "Inf"),
    SAMPLE("1.5e-999", SQLITE_FLOAT, "0.0"),
    SAMPLE("0x10", SQLITE_TEXT, "0x10"),
    SAMPLE("1_0", SQLITE_TEXT, "1_0"),
    SAMPLE("12a", SQLITE_TEXT, "12a"),
    SAMPLE("NaN", SQLITE_TEXT, "NaN"),
    SAMPLE("Inf", SQLITE_TEXT, "Inf"),
    SAMPLE(" \t.\r", SQLITE_TEXT, " \t.\r"),
    SAMPLE("", SQLITE_TEXT, ""),
};

static void convert(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    REQUIRE(argc == 1);
    int tag = sqlite3_value_numeric_type(args[0]);
    REQUIRE(tag == sqlite3_value_type(args[0]));
    sqlite3_result_value(ctx, args[0]);
}

static void check(sqlite3_stmt *s, const struct sample *item) {
    REQUIRE(!sqlite3_bind_text(s, 1, item->input, item->size, SQLITE_STATIC));
    REQUIRE(sqlite3_step(s) == SQLITE_ROW);
    REQUIRE(sqlite3_column_type(s, 0) == SQLITE_TEXT);
    REQUIRE(sqlite3_column_type(s, 1) == item->type);
    const unsigned char *converted = sqlite3_column_text(s, 1);
    REQUIRE(converted && !strcmp((const char *)converted, item->text));
    sqlite3_value *copy = sqlite3_value_dup(sqlite3_column_value(s, 0));
    REQUIRE(copy && sqlite3_value_type(copy) == SQLITE_TEXT);
    sqlite3_value *original = sqlite3_value_dup(copy);
    REQUIRE(original && sqlite3_value_text16(copy));
    REQUIRE(!sqlite3_reset(s) && !sqlite3_clear_bindings(s));

    REQUIRE(sqlite3_value_numeric_type(copy) == item->type);
    REQUIRE(sqlite3_value_numeric_type(copy) == item->type);
    REQUIRE(sqlite3_value_type(copy) == item->type);
    const unsigned char *value = sqlite3_value_text(copy);
    REQUIRE(value && !strcmp((const char *)value, item->text));
    REQUIRE(sqlite3_value_bytes(copy) == (int)strlen(item->text));
    REQUIRE(sqlite3_value_bytes16(copy) == (int)strlen(item->text) * 2);
    REQUIRE(!sqlite3_bind_value(s, 1, copy));
    sqlite3_value_free(copy);
    REQUIRE(sqlite3_value_type(original) == SQLITE_TEXT);
    value = sqlite3_value_text(original);
    REQUIRE(value && sqlite3_value_bytes(original) == item->size);
    REQUIRE(!memcmp(value, item->input, (size_t)item->size));
    sqlite3_value_free(original);
    REQUIRE(sqlite3_step(s) == SQLITE_ROW);
    REQUIRE(sqlite3_column_type(s, 0) == item->type && sqlite3_column_type(s, 1) == item->type);
    REQUIRE(!sqlite3_reset(s));
}

int main(void) {
    sqlite3 *db = NULL;
    sqlite3_stmt *s = NULL;
    REQUIRE(!sqlite3_open(":memory:", &db));
    REQUIRE(!sqlite3_create_function(db, "as_number", 1, SQLITE_UTF8, NULL, convert, NULL, NULL));
    REQUIRE(!sqlite3_prepare_v2(db, "SELECT ?1, as_number(?1)", -1, &s, NULL));
    for (size_t i = 0; i < sizeof samples / sizeof *samples; ++i) check(s, &samples[i]);
    REQUIRE(!sqlite3_bind_blob(s, 1, "123", 3, SQLITE_STATIC));
    REQUIRE(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 1) == SQLITE_BLOB);
    REQUIRE(sqlite3_column_bytes(s, 1) == 3 && !memcmp(sqlite3_column_blob(s, 1), "123", 3));
    REQUIRE(!sqlite3_reset(s) && !sqlite3_clear_bindings(s));
    REQUIRE(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 1) == SQLITE_NULL);
    REQUIRE(!sqlite3_finalize(s) && !sqlite3_close(db));
    puts("PASS numeric affinity, callback values, independent copies and detached bindings");
    return 0;
}
