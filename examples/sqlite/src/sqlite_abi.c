#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sqlite3.h>

// Byte addresses cross the qq boundary as integers. Handle pointers keep their C tags.
_Static_assert(sizeof(uintptr_t) <= sizeof(uint64_t), "SQLite byte address width");

// Keep the configured lock wait through COMMIT and refuse process-wide changes during preparation.
static int qq_sqlite_authorize(void *unused, int action, const char *name, const char *arg,
                               const char *schema, const char *origin) {
    (void)unused;
    (void)schema;
    (void)origin;
    if (action == SQLITE_PRAGMA && name && arg &&
        (sqlite3_stricmp(name, "busy_timeout") == 0 ||
         sqlite3_stricmp(name, "temp_store_directory") == 0 ||
         sqlite3_stricmp(name, "data_store_directory") == 0 ||
         sqlite3_stricmp(name, "soft_heap_limit") == 0 ||
         sqlite3_stricmp(name, "hard_heap_limit") == 0)) {
        return SQLITE_DENY;
    }
    return SQLITE_OK;
}

int32_t qq_sqlite_open(uint64_t path, sqlite3 **out, int32_t flags) {
    int rc = sqlite3_open_v2((const char *)(uintptr_t)path, out, flags, NULL);
    if (rc != SQLITE_OK) {
        return rc;
    }
    return sqlite3_set_authorizer(*out, qq_sqlite_authorize, NULL);
}

// Return the byte count, -1 for a prepare error or -2 for a policy denial.
int32_t qq_sqlite_prepare(sqlite3 *db, uint64_t address, int32_t size, sqlite3_stmt **out) {
    const char *sql = (const char *)(uintptr_t)address;
    const char *tail = NULL;
    int rc = sqlite3_prepare_v2(db, sql, size, out, &tail);
    if (rc == SQLITE_AUTH) {
        return -2;
    }
    if (rc != SQLITE_OK || tail == NULL) {
        return -1;
    }
    return (int32_t)(tail - sql);
}

int32_t qq_sqlite_bind_data(sqlite3_stmt *stmt, int32_t index, uint64_t address, int32_t size, bool blob) {
    // SQLite treats a null pointer as SQL NULL even when the size is zero.
    const char *data = size == 0 ? "" : (const char *)(uintptr_t)address;
    if (blob) {
        return sqlite3_bind_blob(stmt, index, data, size, SQLITE_TRANSIENT);
    }
    return sqlite3_bind_text(stmt, index, data, size, SQLITE_TRANSIENT);
}

int32_t qq_sqlite_bind_int64(sqlite3_stmt *stmt, int32_t index, int64_t value) {
    return sqlite3_bind_int64(stmt, index, (sqlite3_int64)value);
}

uint64_t qq_sqlite_column_data(sqlite3_stmt *stmt, int32_t col, bool blob) {
    const void *data = blob ? sqlite3_column_blob(stmt, col) : sqlite3_column_text(stmt, col);
    return data ? (uint64_t)(uintptr_t)data : 0;
}

int64_t qq_sqlite_column_int64(sqlite3_stmt *stmt, int32_t col) {
    return (int64_t)sqlite3_column_int64(stmt, col);
}
