/* SPDX-License-Identifier: Apache-2.0 */
#define _POSIX_C_SOURCE 200809L
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
#define FLAGS (SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_URI)

static void same(const char *actual, const char *expected) {
    CHECK(actual && !strcmp(actual, expected));
}

static void metadata(sqlite3_filename f, const char *path) {
    const char *keys[] = {"tag", "tag", "empty", "enabled", "count"};
    CHECK(f);
    same(sqlite3_filename_database(f), path);
    for (int i = 0; i < 5; ++i) same(sqlite3_uri_key(f, i), keys[i]);
    CHECK(!sqlite3_uri_key(f, 5) && !sqlite3_uri_parameter(f, "ignored"));
    same(sqlite3_uri_parameter(f, "tag"), "a&b=c#+z");
    same(sqlite3_uri_parameter(f, "empty"), "");
    CHECK(sqlite3_uri_boolean(f, "enabled", 0) == 1);
    CHECK(sqlite3_uri_int64(f, "count", 0) == -4294967297LL);
}

/* SQLite permits either NULL or an empty filename for these databases. */
static void no_file(sqlite3_filename name) {
    CHECK(!name || (!*name && !sqlite3_uri_key(name, 0)));
}

static void disk(void) {
    char cwd[4096], path[sizeof cwd + 32];
    CHECK(getcwd(cwd, sizeof cwd));
    int written = snprintf(path, sizeof path, "%s/item #?.db", cwd);
    CHECK(written > 0 && (size_t)written < sizeof path);
    size_t n = (size_t)written;
    char uri[] = "file:./item%20%23%3F.db?t%61g=a%26b%3Dc%23+z&tag=later"
                 "&empty&enabled=y%45s&count=%2D4294967297#ignored=1";
    sqlite3 *db = NULL, *other = NULL;
    CHECK(!sqlite3_open_v2(uri, &db, FLAGS, NULL));
    memset(uri, 0, sizeof uri);
    CHECK(!mkdir("nested", 0700) && !chdir("nested"));

    sqlite3_filename name = sqlite3_db_filename(db, "main");
    same(name, path);
    sqlite3_filename journal = sqlite3_filename_journal(name);
    sqlite3_filename wal = sqlite3_filename_wal(name);
    CHECK(journal && !strncmp(journal, path, n) && !strcmp(journal + n, "-journal"));
    CHECK(wal && !strncmp(wal, path, n) && !strcmp(wal + n, "-wal"));
    no_file(sqlite3_db_filename(db, "absent"));
    same(sqlite3_db_filename(db, "MaIn"), path);

    /* Another connection to the same file has no URI parameters. */
    CHECK(!sqlite3_open_v2(path, &other, SQLITE_OPEN_READWRITE, NULL));
    sqlite3_filename plain = sqlite3_db_filename(other, "main");
    same(plain, path);
    CHECK(!sqlite3_uri_key(plain, 0) && !sqlite3_uri_parameter(plain, "tag"));
    CHECK(!sqlite3_close(other));
    CHECK(!sqlite3_exec(db, "CREATE TABLE t(n int)", NULL, NULL, NULL));
    metadata(name, path);
    metadata(journal, path);
    metadata(wal, path);
    CHECK(!sqlite3_close(db) && !remove(path));
    CHECK(!chdir(cwd) && !rmdir("nested"));
}

int main(void) {
    const char *base = getenv("TMPDIR");
    if (!base || !*base) base = "/tmp";
    char dir[4096], origin[4096];
    int n = snprintf(dir, sizeof dir, "%s/qqlite-db-name.XXXXXX", base);
    CHECK(n > 0 && (size_t)n < sizeof dir && mkdtemp(dir));
    CHECK(getcwd(origin, sizeof origin) && !chdir(dir));
    const char *names[] = {":memory:", "file:local.db?mode=memory&tag=x", ""};
    for (size_t i = 0; i < sizeof names / sizeof *names; ++i) {
        sqlite3 *db = NULL;
        CHECK(!sqlite3_open_v2(names[i], &db, FLAGS, NULL));
        no_file(sqlite3_db_filename(db, "main"));
        CHECK(!sqlite3_close(db));
    }
    disk();
    CHECK(!chdir(origin) && !rmdir(dir));
    puts("PASS connection filenames and URI metadata for database, journal and WAL");
    return 0;
}
