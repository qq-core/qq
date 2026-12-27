/* Keep C string pointer types and allocator contracts at the public boundary. */
#include <sqlite3.h>
#include <stdint.h>
#include "names.h"

struct qqlite_name_parts {
    const char *db, *journal, *wal;
    const char **params;
    uint64_t count;
};

const uint8_t *qq_name_part(const struct qqlite_name_parts *p, uint64_t i) {
    if (!i) return (const uint8_t *)p->db;
    if (i <= p->count) return (const uint8_t *)p->params[i - 1];
    if (i == p->count + 1) return (const uint8_t *)"";
    return (const uint8_t *)(i == p->count + 2 ? p->journal : p->wal);
}

uint8_t *qq_name_allocate(uint64_t size) {
    return sqlite3_malloc64(size);
}

void qq_name_release(uint8_t *data) {
    sqlite3_free(data);
}

sqlite3_filename sqlite3_create_filename(const char *db, const char *journal, const char *wal,
                                         int count, const char **params) {
    if (count < 0 || (count && !params)) return 0;
    struct qqlite_name_parts parts = {db, journal, wal, params, (uint64_t)count * 2};
    return (const char *)qq_names_make(&parts, (unsigned)count);
}

void sqlite3_free_filename(sqlite3_filename name) {
    qq_names_free((const uint8_t *)name);
}

const char *sqlite3_filename_database(sqlite3_filename name) {
    return (const char *)qq_names_path((const uint8_t *)name, 0);
}

const char *sqlite3_filename_journal(sqlite3_filename name) {
    return (const char *)qq_names_path((const uint8_t *)name, 1);
}

const char *sqlite3_filename_wal(sqlite3_filename name) {
    return (const char *)qq_names_path((const uint8_t *)name, 2);
}

const char *sqlite3_uri_key(sqlite3_filename name, int index) {
    return (const char *)qq_names_lookup((const uint8_t *)name, 0, index);
}

const char *sqlite3_uri_parameter(sqlite3_filename name, const char *key) {
    if (!key) return NULL;
    return (const char *)qq_names_lookup((const uint8_t *)name, (const uint8_t *)key, 0);
}

int sqlite3_uri_boolean(sqlite3_filename name, const char *key, int fallback) {
    return qq_names_boolean((const uint8_t *)sqlite3_uri_parameter(name, key), fallback);
}

sqlite3_int64 sqlite3_uri_int64(sqlite3_filename name, const char *key, sqlite3_int64 fallback) {
    return qq_names_integer((const uint8_t *)sqlite3_uri_parameter(name, key), fallback);
}
