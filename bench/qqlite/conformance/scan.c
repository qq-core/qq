/* One in-memory database per case. Preserve storage class, all bytes and binary64 values. */
#include <sqlite3.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

static int cell(sqlite3_stmt *s, int col) {
    int type = sqlite3_column_type(s, col);
    if (type == SQLITE_NULL) {
        putchar('n');
    } else if (type == SQLITE_INTEGER) {
        printf("i%" PRId64, (int64_t)sqlite3_column_int64(s, col));
    } else if (type == SQLITE_FLOAT) {
        double x = sqlite3_column_double(s, col);
        uint64_t bits;
        _Static_assert(sizeof(bits) == sizeof(x), "binary64");
        memcpy(&bits, &x, sizeof(bits));
        printf("r%016" PRIx64, bits);
    } else if (type == SQLITE_TEXT || type == SQLITE_BLOB) {
        int text = type == SQLITE_TEXT;
        const unsigned char *data = text ? sqlite3_column_text(s, col) : sqlite3_column_blob(s, col);
        int n = sqlite3_column_bytes(s, col);
        if (n < 0 || (!data && (text || n))) return 1;
        putchar(text ? 't' : 'b');
        for (int i = 0; i < n; ++i) printf("%02x", data[i]);
    } else {
        return 1;
    }
    return 0;
}

static int run(sqlite3 *db, const char *sql, const char **phase) {
    *phase = "prepare";
    sqlite3_stmt *s = NULL;
    const char *tail = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &s, &tail);
    if (rc != SQLITE_OK) return rc;
    if (!s || !tail || tail[strspn(tail, " \t\r\n")]) {
        *phase = NULL;
        fputs("expected exactly one complete statement\n", stderr);
        sqlite3_finalize(s);
        return SQLITE_ERROR;
    }
    *phase = "step";
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        int n = sqlite3_column_count(s);
        for (int i = 0; i < n; ++i) {
            if (i) putchar(' ');
            if (cell(s, i)) {
                *phase = NULL;
                fputs("invalid result cell\n", stderr);
                sqlite3_finalize(s);
                return SQLITE_ERROR;
            }
        }
        putchar('\n');
    }
    int end = sqlite3_finalize(s);
    if (rc == SQLITE_OK) {
        *phase = NULL;
        fputs("unexpected SQLITE_OK from sqlite3_step\n", stderr);
        return SQLITE_ERROR;
    }
    if (rc != SQLITE_DONE) return rc;
    *phase = "finalize";
    return end;
}

int main(int argc, char **argv) {
#ifdef ORACLE
    if (argc == 1) {
        printf("%s %s\n", sqlite3_libversion(), sqlite3_sourceid());
        return 0;
    }
#endif
    sqlite3 *db = NULL;
    const char *phase = "open";
    int rc = sqlite3_open_v2(":memory:", &db, SQLITE_OPEN_CREATE | SQLITE_OPEN_READWRITE, NULL);
    int recovery = argc > 1 && strcmp(argv[1], "--recover") == 0;
    for (int i = 1 + recovery; rc == SQLITE_OK && i < argc; ++i) {
        rc = run(db, argv[i], &phase);
        if (rc == SQLITE_OK) puts(".");
        else if (recovery && phase) {
            printf("!%s %d\n", phase, rc);
            rc = SQLITE_OK;
        }
    }
    if (rc && phase) fprintf(stderr, "SQLite %d %s\n", rc, db ? sqlite3_errmsg(db) : "open failed");
    return sqlite3_close_v2(db) || rc || ferror(stdout);
}
