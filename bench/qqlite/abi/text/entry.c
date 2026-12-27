/* Match the SQLite header's exact character, integer and pointer types. */
#include <sqlite3.h>
#include "qqlite.h"

sqlite3_int64 sqlite3_incomplete(const char *sql) {
    return qq_incomplete((const uint8_t *)sql);
}

int sqlite3_complete(const char *sql) {
    return sqlite3_incomplete(sql) == 0;
}

int sqlite3_complete16(const void *sql) {
    return qq_complete16(sql);
}
