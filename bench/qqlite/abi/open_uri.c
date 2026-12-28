/* SPDX-License-Identifier: Apache-2.0 */
#define _POSIX_C_SOURCE 200809L
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define RO SQLITE_OPEN_READONLY
#define RW SQLITE_OPEN_READWRITE
#define RWC (RW | SQLITE_OPEN_CREATE)
#define URI SQLITE_OPEN_URI
#define DISK "payload #+%.sqlite"
#define ENCODED "file:payload%20%23+%25.sqlite"

struct probe {
    const char *name;
    int flags, code, readonly, marker;
    const char *message;
};

static void open_file(struct probe p) {
    sqlite3 *db = NULL;
    int rc = sqlite3_open_v2(p.name, &db, p.flags, NULL);
    if (rc != p.code || !db) fprintf(stderr, "open %s returned %d, expected %d: %s\n",
        p.name ? p.name : "(null)", rc, p.code, db ? sqlite3_errmsg(db) : "(null)");
    CHECK(rc == p.code && db && sqlite3_errcode(db) == rc);
    if (rc) {
        if (p.message) CHECK(!strcmp(sqlite3_errmsg(db), p.message));
    } else {
        CHECK(sqlite3_db_readonly(db, "main") == p.readonly);
        sqlite3_stmt *stmt = NULL;
        rc = sqlite3_prepare_v2(db, "SELECT n FROM marker", -1, &stmt, NULL);
        if (p.marker) {
            CHECK(!rc && sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_int(stmt, 0) == p.marker);
            CHECK(sqlite3_step(stmt) == SQLITE_DONE);
        } else CHECK(rc == SQLITE_ERROR && !stmt);
        CHECK(!sqlite3_finalize(stmt));
        rc = sqlite3_exec(db, p.marker ? "UPDATE marker SET n=n+1" : "CREATE TABLE marker(n int)",
            NULL, NULL, NULL);
        CHECK(rc == (p.readonly ? SQLITE_READONLY : SQLITE_OK));
        if (p.marker && !p.readonly) {
            CHECK(sqlite3_changes(db) == 1);
            CHECK(!sqlite3_exec(db, "UPDATE marker SET n=n-1", NULL, NULL, NULL));
        }
    }
    CHECK(!sqlite3_close(db));
}

static void local_authority(void) {
    char cwd[4096], uri[3 * sizeof cwd + 80];
    CHECK(getcwd(cwd, sizeof cwd));
    const char prefix[] = "file://localhost";
    memcpy(uri, prefix, sizeof prefix - 1);
    size_t out = sizeof prefix - 1;
    const char hex[] = "0123456789ABCDEF";
    for (size_t i = 0; cwd[i]; ++i) {
        unsigned char c = (unsigned char)cwd[i];
        if (c == '/') uri[out++] = (char)c;
        else {
            uri[out++] = '%';
            uri[out++] = hex[c >> 4];
            uri[out++] = hex[c & 15];
        }
    }
    const char tail[] = "/payload%20%23%2B%25.sqlite?mode=ro";
    memcpy(uri + out, tail, sizeof tail);
    open_file((struct probe){uri, RWC | URI, SQLITE_OK, 1, 81, NULL});
}

int main(void) {
    const char *base = getenv("TMPDIR");
    if (!base || !base[0]) base = "/tmp";
    char dir[4096];
    int len = snprintf(dir, sizeof dir, "%s/qqlite-open-uri.XXXXXX", base);
    CHECK(len > 0 && (size_t)len < sizeof dir && mkdtemp(dir));
    char origin[4096];
    CHECK(getcwd(origin, sizeof origin) && !chdir(dir));

    sqlite3 *db = NULL;
    CHECK(!sqlite3_open(DISK, &db));
    CHECK(!sqlite3_exec(db, "CREATE TABLE marker(n int); INSERT INTO marker VALUES(81)", NULL, NULL, NULL));
    CHECK(!sqlite3_close(db));
    const struct probe cases[] = {
        {DISK, RW | URI, SQLITE_OK, 0, 81, NULL},
        {ENCODED "?mode=ro#other?mode=rw", RWC | URI, SQLITE_OK, 1, 81, NULL},
        {ENCODED "?m%6Fde=r%77", RWC | URI, SQLITE_OK, 0, 81, NULL},
        {ENCODED "%00tail?mode=ro%00tail", RWC | URI, SQLITE_OK, 1, 81, NULL},
        {ENCODED "?other=a%26mode=ro&mode=rw", RWC | URI, SQLITE_OK, 0, 81, NULL},
        {ENCODED "?mode=ro", RW, SQLITE_CANTOPEN, 0, 0, NULL},
        {ENCODED "?mode=ro&mode=rw", RWC | URI, SQLITE_PERM, 0, 0, "access mode not allowed: rw"},
        {ENCODED "?mode=rw&mode=ro", RWC | URI, SQLITE_OK, 1, 81, NULL},
        {ENCODED "?mode=ro&mode=rwc", RWC | URI, SQLITE_PERM, 0, 0, "access mode not allowed: rwc"},
        {ENCODED "?mode=rw", RO | URI, SQLITE_PERM, 0, 0, "access mode not allowed: rw"},
        {ENCODED "?mode=ro&cache=shared&cache=private", RWC | URI, SQLITE_OK, 1, 81, NULL},
        {ENCODED "?mode=ro&cache=unknown", RWC | URI, SQLITE_ERROR, 0, 0, "no such cache mode: unknown"},
        {ENCODED "?mode=RO", RWC | URI, SQLITE_ERROR, 0, 0, "no such access mode: RO"},
        {ENCODED "?mode", RWC | URI, SQLITE_ERROR, 0, 0, "no such access mode: "},
        {ENCODED "?vfs=absent&mode=wrong", RWC | URI, SQLITE_ERROR, 0, 0, "no such access mode: wrong"},
        {ENCODED "?mode=ro&vfs=absent", RWC | URI, SQLITE_ERROR, 0, 0, "no such vfs: absent"},
        {"file://remote/ignored?mode=memory", RWC | URI, SQLITE_ERROR, 0, 0, "invalid uri authority: remote"},
        {"file:absent.sqlite?mode=ro", RWC | URI, SQLITE_CANTOPEN, 0, 0, NULL},
        {"file:absent.sqlite?mode=rw", RWC | URI, SQLITE_CANTOPEN, 0, 0, NULL},
        {"file:absent.sqlite?mode=rwc", RW | URI, SQLITE_PERM, 0, 0, "access mode not allowed: rwc"},
        {"file:memory.sqlite?mode=memory", RO | URI, SQLITE_OK, 0, 0, NULL},
        {"file:memory.sqlite?mode=memory", RWC | URI, SQLITE_OK, 0, 0, NULL},
        {ENCODED, RWC | URI | SQLITE_OPEN_MEMORY, SQLITE_OK, 0, 0, NULL},
        {ENCODED "?mode=ro", RWC | URI | SQLITE_OPEN_MEMORY, SQLITE_OK, 1, 81, NULL},
        {NULL, RWC, SQLITE_OK, 0, 0, NULL},
        {DISK, URI, SQLITE_MISUSE, 0, 0, NULL},
        {"file:created%25x.sqlite?mode=rwc", RWC | URI, SQLITE_OK, 0, 0, NULL},
    };
    for (size_t i = 0; i < sizeof cases / sizeof *cases; ++i) open_file(cases[i]);
    local_authority();
    CHECK(access("absent.sqlite", F_OK) && access("memory.sqlite", F_OK));
    CHECK(!sqlite3_open("created%x.sqlite", &db));
    CHECK(!sqlite3_exec(db, "INSERT INTO marker VALUES(1)", NULL, NULL, NULL));
    CHECK(!sqlite3_close(db));
    CHECK(!remove(DISK) && !remove("created%x.sqlite"));
    CHECK(!chdir(origin) && !rmdir(dir));
    puts("PASS URI filename decoding, access modes, failed handles and independent memory opens");
    return 0;
}
