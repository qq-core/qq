/* Compare the native auxiliary and SQLite's bm25 on the same MATCH cursor. */
#include <sqlite3.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int register_qq_bm25(sqlite3 *);

static sqlite3 *db;
static int scores, ordered;
static const char *query;

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "line %d, %s failed on %s (%s)\n", __LINE__, #x, query, db ? sqlite3_errmsg(db) : "open"); \
    exit(1); \
} } while (0)

static void exec(const char *sql) {
    query = sql;
    CHECK(sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK);
}

static sqlite3_stmt *prepare(const char *sql) {
    sqlite3_stmt *s = NULL;
    query = sql;
    CHECK(sqlite3_prepare_v2(db, sql, -1, &s, NULL) == SQLITE_OK);
    return s;
}

static void compare(sqlite3_stmt *a, int i, sqlite3_stmt *b, int j) {
    CHECK(sqlite3_column_type(a, i) == SQLITE_FLOAT);
    CHECK(sqlite3_column_type(b, j) == SQLITE_FLOAT);
    double ref = sqlite3_column_double(a, i), got = sqlite3_column_double(b, j);
    double scale = fmax(fabs(ref), fabs(got));
    if (!isfinite(ref) || !isfinite(got) || fabs(ref - got) > 1e-13 * scale) {
        fprintf(stderr, "MATCH %s, row %lld, column %d, expected %.17g, got %.17g\n",
                query, (long long)sqlite3_column_int64(a, 0), j, ref, got);
        exit(1);
    }
    ++scores;
}

static void sweep(sqlite3_stmt *s, const char *match) {
    query = match;
    CHECK(!sqlite3_bind_text(s, 1, match, -1, SQLITE_STATIC));
    int rc, rows = 0;
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        for (int i = 1; i < sqlite3_column_count(s); i += 2) compare(s, i, s, i + 1);
        ++rows;
    }
    CHECK(rc == SQLITE_DONE && rows > 0);
    CHECK(!sqlite3_reset(s));
}

static void ranking(const char *match) {
    sqlite3_stmt *ref = prepare("SELECT rowid,rank FROM docs(?1,'bm25(6.5,0.25)') ORDER BY rank,rowid");
    sqlite3_stmt *alt = prepare("SELECT rowid,rank FROM docs(?1,'qq_bm25(6.5,0.25)') ORDER BY rank,rowid");
    query = match;
    CHECK(!sqlite3_bind_text(ref, 1, match, -1, SQLITE_STATIC));
    CHECK(!sqlite3_bind_text(alt, 1, match, -1, SQLITE_STATIC));
    int rc, rows = 0;
    while ((rc = sqlite3_step(ref)) == SQLITE_ROW) {
        CHECK(sqlite3_step(alt) == SQLITE_ROW);
        CHECK(sqlite3_column_int64(ref, 0) == sqlite3_column_int64(alt, 0));
        compare(ref, 1, alt, 1);
        ++rows;
    }
    CHECK(rc == SQLITE_DONE && rows > 0 && sqlite3_step(alt) == SQLITE_DONE);
    ordered += rows;
    CHECK(!sqlite3_finalize(ref));
    CHECK(!sqlite3_finalize(alt));
}

static void run(const char *schema, int full) {
    exec(schema);
    exec("INSERT INTO docs(rowid,title,body) VALUES"
         "(-7,'red maps','red red red blue road'),(0,'red sky','maple green road'),"
         "(3,'blue sky','green red map road'),(7,'sky','red blue red blue road'),"
         "(9,'green','blue road map'),(13,'atlas',''),(14,NULL,NULL),"
         "(15,'café maps','bloom dawn iris oak rain mist clouds bay'),"
         "(19,'red road','café one two three four five six seven eight nine ten'),"
         "(1099511627776,'red red','a red green blue sky b')");
    sqlite3_stmt *s = prepare(
        "SELECT rowid,bm25(docs),qq_bm25(docs),bm25(docs,7),qq_bm25(docs,7),"
        "bm25(docs,0,0.25),qq_bm25(docs,0,0.25),bm25(docs,NULL,'2.5',9),qq_bm25(docs,NULL,'2.5',9),"
        "bm25(docs,1+abs(rowid%7),2),qq_bm25(docs,1+abs(rowid%7),2) FROM docs(?1)");
    sweep(s, "red");
    sweep(s, "red OR cafe");
    sweep(s, "map* OR sky");
    sweep(s, "red NOT blue");
    sweep(s, "red AND road");
    sweep(s, "atlas OR iris OR oak OR mist OR clouds OR bloom OR rain OR bay OR dawn OR ten OR sky");
    if (full) {
        sweep(s, "title:red OR body:blue");
        sweep(s, "\"red blue\" OR \"red green\"");
        sweep(s, "NEAR(red blue, 2)");
        sweep(s, "red OR red OR title:sky");
        sweep(s, "^red OR \"red red\"");
        exec("UPDATE docs SET body='iris rare' WHERE rowid=9");
        exec("DELETE FROM docs WHERE rowid=7");
        sweep(s, "iris OR rare OR red");
        ranking("red OR iris");
    }
    ranking("red OR road OR cafe");
    CHECK(!sqlite3_finalize(s));
    s = prepare("SELECT qq_bm25(docs) FROM docs('red')");
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(!sqlite3_reset(s));
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(!sqlite3_finalize(s));
    exec("DROP TABLE docs");
}

int main(void) {
    query = "version";
    CHECK(sqlite3_libversion_number() == 3055000);
    CHECK(!strcmp(sqlite3_sourceid(), SQLITE_SOURCE_ID));
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!register_qq_bm25(db));
    run("CREATE VIRTUAL TABLE docs USING fts5(title,body)", 1);
    run("CREATE VIRTUAL TABLE docs USING fts5(title,body,columnsize=0)", 1);
    run("CREATE VIRTUAL TABLE docs USING fts5(title,body,detail=column)", 0);
    run("CREATE VIRTUAL TABLE docs USING fts5(title,body,content='',detail=none)", 0);
    CHECK(!sqlite3_close(db));
    printf("PASS %d FTS5 scores including %d ordered rows\n", scores, ordered);
    return 0;
}
