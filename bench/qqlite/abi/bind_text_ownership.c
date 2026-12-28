/* SPDX-License-Identifier: Apache-2.0 */
#include <sqlite3.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define REQUIRE(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #expr); exit(1); \
} } while (0)

struct trace {
    char released[7];
    size_t count;
    sqlite3 *db;
    int codes[6];
};
struct owner {
    char data[10];
    struct trace *trace;
    char label, *change, byte;
};
struct text { const char *name; int encoding; int size; const char *data; };

static const char word[] = "\xe6\xb0\xb4\xf0\x9f\x98\x80";
static const struct text utf8 = {"utf8", SQLITE_UTF8, 7, word};
static const struct text le = {"utf16le", SQLITE_UTF16LE, 6, "\x34\x6c\x3d\xd8\0\xde\0"};
static const struct text be = {"utf16be", SQLITE_UTF16BE, 6, "\x6c\x34\xd8\x3d\xde\0\0"};

static void release(void *p) {
    struct owner *owner = p;
    struct trace *t = owner->trace;
    REQUIRE(t->count < sizeof t->released - 1);
    if (t->db) t->codes[t->count] = sqlite3_errcode(t->db);
    t->released[t->count++] = owner->label;
    if (owner->change) *owner->change = owner->byte;
    free(owner);
}

static const char *released(const struct trace *t) { return t->count ? t->released : "-"; }

static struct owner *make_owner(struct trace *t, char label) {
    struct owner *owner = calloc(1, sizeof *owner);
    REQUIRE(owner);
    owner->trace = t;
    owner->label = label;
    return owner;
}

static void bind_text(sqlite3_stmt *stmt, const struct text *text, struct trace *t, char label) {
    struct owner *owner = make_owner(t, label);
    REQUIRE(text->size >= 0 && (size_t)text->size < sizeof owner->data - 1);
    memcpy(owner->data, text->data, (size_t)text->size);
    if (text->encoding == SQLITE_UTF16) {
        REQUIRE(sqlite3_bind_text16(stmt, 1, owner->data, text->size, release) == SQLITE_OK);
    } else if (text->encoding == SQLITE_UTF8) {
        REQUIRE(sqlite3_bind_text(stmt, 1, owner->data, text->size, release) == SQLITE_OK);
    } else {
        REQUIRE(sqlite3_bind_text64(stmt, 1, owner->data, (sqlite3_uint64)text->size, release,
                                    (unsigned char)text->encoding) == SQLITE_OK);
    }
}

static void row(sqlite3_stmt *stmt) {
    REQUIRE(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_TEXT);
    const unsigned char *text = sqlite3_column_text(stmt, 0);
    REQUIRE(text && sqlite3_column_bytes(stmt, 0) == (int)sizeof word - 1);
    REQUIRE(memcmp(text, word, sizeof word) == 0);
}

static void exercise(sqlite3 *db, const char *dbenc, const struct text *first, const struct text *second) {
    sqlite3_stmt *stmt = NULL;
    struct trace t = {0};
    REQUIRE(sqlite3_prepare_v2(db, "SELECT ?1", -1, &stmt, NULL) == SQLITE_OK);
    bind_text(stmt, first, &t, 'a');
    printf("%s/%s/%s bind=%s", dbenc, first->name, second->name, released(&t));
    row(stmt);
    printf(" row=%s", released(&t));
    REQUIRE(sqlite3_reset(stmt) == SQLITE_OK);
    printf(" reset=%s", released(&t));
    bind_text(stmt, second, &t, 'b');
    printf(" rebind=%s", released(&t));
    row(stmt);
    printf(" row=%s", released(&t));
    REQUIRE(sqlite3_reset(stmt) == SQLITE_OK);
    printf(" reset=%s", released(&t));
    REQUIRE(sqlite3_clear_bindings(stmt) == SQLITE_OK);
    printf(" clear=%s", released(&t));
    REQUIRE(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_NULL);
    REQUIRE(sqlite3_reset(stmt) == SQLITE_OK);
    bind_text(stmt, first, &t, 'c');
    printf(" final-bind=%s", released(&t));
    REQUIRE(sqlite3_finalize(stmt) == SQLITE_OK);
    REQUIRE(t.count == 3 && strchr(t.released, 'a') && strchr(t.released, 'b') && strchr(t.released, 'c'));
    printf(" finalize=%s\n", released(&t));
}

struct replacement {
    const char *label, *sql;
    int index, len;
    char input[8];
    size_t change;
    char byte;
    int type;
    bool wide;
};

// Let the previous destructor update a separate, live input buffer. This
// makes the order of release, length measurement and copying observable.
static void replace(sqlite3 *db, struct replacement next) {
    struct trace t = {0};
    sqlite3_stmt *stmt = NULL;
    REQUIRE(sqlite3_prepare_v2(db, next.sql, -1, &stmt, NULL) == SQLITE_OK);
    struct owner *old = make_owner(&t, 'a');
    memcpy(old->data, "prior", 5);
    old->change = next.input + next.change;
    old->byte = next.byte;
    bool blob = next.type == SQLITE_BLOB;
    int rc = blob ? sqlite3_bind_blob(stmt, next.index, old->data, 5, release)
                  : sqlite3_bind_text(stmt, next.index, old->data, 5, release);
    REQUIRE(rc == SQLITE_OK && t.count == 0);
    if (blob) rc = sqlite3_bind_blob(stmt, next.index, next.input, next.len, SQLITE_TRANSIENT);
    else if (next.wide) rc = sqlite3_bind_text16(stmt, next.index, next.input, next.len, SQLITE_TRANSIENT);
    else rc = sqlite3_bind_text(stmt, next.index, next.input, next.len, SQLITE_TRANSIENT);
    REQUIRE(rc == SQLITE_OK && t.count == 1 && next.input[next.change] == next.byte);
    REQUIRE(sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == next.type);
    const void *value = blob ? sqlite3_column_blob(stmt, 0) : sqlite3_column_text(stmt, 0);
    int size = sqlite3_column_bytes(stmt, 0);
    REQUIRE(next.type == SQLITE_NULL ? !value && size == 0 : value && size > 0);
    printf("%s length=%d bytes=", next.label, size);
    for (int i = 0; i < size; ++i) printf("%02x", ((const unsigned char *)value)[i]);
    printf(" retired=%s\n", released(&t));
    REQUIRE(sqlite3_finalize(stmt) == SQLITE_OK && t.count == 1);
}

// A numbered parameter leaves bindable holes. Clear and finalize visit them
// in parameter order even if the statement never reads them.
static void sparse(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    REQUIRE(sqlite3_prepare_v2(db, "SELECT ?27, ?1, ?15, ?27", -1, &stmt, NULL) == SQLITE_OK);
    const int slots[] = {27, 9, 3, 1, 16, 15};
    for (int pass = 0; pass < 2; ++pass) {
        struct trace t = {0};
        for (size_t i = 0; i < sizeof slots / sizeof slots[0]; ++i) {
            struct owner *owner = make_owner(&t, "abcdef"[i]);
            owner->data[0] = owner->label;
            REQUIRE(sqlite3_bind_text(stmt, slots[i], owner->data, 1, release) == SQLITE_OK);
        }
        REQUIRE(sqlite3_step(stmt) == SQLITE_ROW);
        for (int i = 0; i < 4; ++i) {
            const unsigned char *value = sqlite3_column_text(stmt, i);
            REQUIRE(value && sqlite3_column_bytes(stmt, i) == 1 && value[0] == "adfa"[i]);
        }
        REQUIRE(sqlite3_reset(stmt) == SQLITE_OK && t.count == 0);
        if (pass) REQUIRE(sqlite3_finalize(stmt) == SQLITE_OK);
        else REQUIRE(sqlite3_clear_bindings(stmt) == SQLITE_OK);
        REQUIRE(t.count == 6);
        printf("sparse %s=%s\n", pass ? "finalize" : "clear", released(&t));
    }
}

static void status_during_rebind(sqlite3 *db) {
    sqlite3_stmt *stmt = NULL;
    struct trace t = {.db = db};
    REQUIRE(sqlite3_prepare_v2(db, "SELECT ?1", -1, &stmt, NULL) == SQLITE_OK);
    bind_text(stmt, &utf8, &t, 'a');
    REQUIRE(sqlite3_bind_int(stmt, 2, 1) == SQLITE_RANGE && t.count == 0);
    bind_text(stmt, &le, &t, 'b');
    int rc = sqlite3_errcode(db);
    row(stmt);
    REQUIRE(sqlite3_finalize(stmt) == SQLITE_OK && t.count == 2);
    printf("rebind %c=%d %c=%d result=%d\n", t.released[0], t.codes[0], t.released[1], t.codes[1], rc);
}

static void check_replacement(bool little) {
    sqlite3 *db = NULL;
    REQUIRE(sqlite3_open(":memory:", &db) == SQLITE_OK);
    const char *single = "SELECT ?1";
    const struct replacement cases[] = {
        {"replace-text", single, 1, 5, "bfter", 0, 'a', SQLITE_TEXT, false},
        {"replace-blob", single, 1, 5, "bfter", 0, 'a', SQLITE_BLOB, false},
        {"negative-utf8", single, 1, -1, "abc", 1, 0, SQLITE_TEXT, false},
        {"negative-utf16", single, 1, -1, {0}, little ? 2u : 3u, 0, SQLITE_TEXT, true},
        {"replace-hole", "SELECT ?11", 3, -1, "abc", 1, 0, SQLITE_NULL, false},
    };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; ++i) {
        struct replacement next = cases[i];
        if (next.wide) memcpy(next.input, little ? "a\0b\0c\0\0" : "\0a\0b\0c\0", sizeof next.input);
        replace(db, next);
    }
    sparse(db);
    status_during_rebind(db);
    REQUIRE(sqlite3_close(db) == SQLITE_OK);
}

int main(void) {
    const uint16_t endian_probe = 1;
    const bool native_le = *(const unsigned char *)&endian_probe == 1;
    const struct text sources[] = {
        utf8, {"utf8-zt", SQLITE_UTF8_ZT, 7, word}, le, be,
        {"native16", SQLITE_UTF16, 6, native_le ? le.data : be.data},
        {"bom-le", SQLITE_UTF16BE, 8, "\xff\xfe\x34\x6c\x3d\xd8\0\xde"},
        {"bom-be", SQLITE_UTF16LE, 8, "\xfe\xff\x6c\x34\xd8\x3d\xde\0"},
    };
    const char *encodings[] = {"UTF-8", "UTF-16le", "UTF-16be"};
    for (size_t i = 0; i < sizeof encodings / sizeof encodings[0]; ++i) {
        char sql[96];
        sqlite3 *db = NULL;
        REQUIRE(sqlite3_open(":memory:", &db) == SQLITE_OK);
        int n = snprintf(sql, sizeof sql, "PRAGMA encoding='%s'; CREATE TABLE example (name TEXT)", encodings[i]);
        REQUIRE(n > 0 && (size_t)n < sizeof sql && sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK);
        sqlite3_stmt *pragma = NULL;
        REQUIRE(sqlite3_prepare_v2(db, "PRAGMA encoding", -1, &pragma, NULL) == SQLITE_OK);
        REQUIRE(sqlite3_step(pragma) == SQLITE_ROW);
        REQUIRE(sqlite3_column_type(pragma, 0) == SQLITE_TEXT);
        const unsigned char *encoding = sqlite3_column_text(pragma, 0);
        REQUIRE(encoding && strcmp((const char *)encoding, encodings[i]) == 0);
        REQUIRE(sqlite3_finalize(pragma) == SQLITE_OK);
        for (size_t j = 0; j < sizeof sources / sizeof sources[0]; ++j) {
            exercise(db, encodings[i], &sources[j], j < 2 ? &be : &utf8);
        }
        REQUIRE(sqlite3_close(db) == SQLITE_OK);
    }
    check_replacement(native_le);
    return 0;
}
