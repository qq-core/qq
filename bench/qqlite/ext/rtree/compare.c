/* The reference scans all boxes and computes point-to-box distance in SQL. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int qq_intersects(sqlite3_rtree_geometry *, int, sqlite3_rtree_dbl *, int *);
int qq_nearest(sqlite3_rtree_query_info *);

static sqlite3 *db;
static int started, ended, destroyed, branches, leaves, comparisons;

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "line %d, %s failed\n", __LINE__, #x); exit(1); \
} } while (0)

static void exec(const char *sql) {
    int rc = sqlite3_exec(db, sql, NULL, NULL, NULL);
    if (rc) fprintf(stderr, "%s on %s\n", sqlite3_errmsg(db), sql);
    CHECK(!rc);
}

static sqlite3_stmt *prepare(const char *sql) {
    sqlite3_stmt *s = NULL;
    CHECK(!sqlite3_prepare_v2(db, sql, -1, &s, NULL));
    return s;
}

static void release(void *p) {
    CHECK(p && *(int *)p > 0);
    ++ended;
    sqlite3_free(p);
}

static void retire(void *p) {
    CHECK(p == &started && started == ended);
    ++destroyed;
}

static int score(sqlite3_rtree_query_info *q) {
    CHECK(q->pContext == &started && !destroyed);
    if (!q->pUser) {
        q->pUser = sqlite3_malloc(sizeof(int));
        CHECK(q->pUser);
        *(int *)q->pUser = 0;
        q->xDelUser = release;
        ++started;
    }
    ++*(int *)q->pUser;
    CHECK(q->iLevel >= 0 && q->iLevel <= q->mxLevel);
    if (q->iLevel) ++branches;
    else ++leaves;
    int rc = qq_nearest(q);
    if (!rc) CHECK(q->rScore >= 0 && q->eWithin >= NOT_WITHIN && q->eWithin <= FULLY_WITHIN);
    return rc;
}

static void bind(sqlite3_stmt *s, double x, double y, double r) {
    CHECK(!sqlite3_bind_double(s, 1, x));
    CHECK(!sqlite3_bind_double(s, 2, y));
    CHECK(!sqlite3_bind_double(s, 3, r));
}

enum { ROWS = 1500 };

static void search(sqlite3_stmt *s, int ranked, double x, double y, double r) {
    sqlite3_stmt *ref = prepare(
        "SELECT id,dx*dx+dy*dy FROM ("
        "SELECT id,max(x0-?1,?1-x1,0.0) AS dx,max(y0-?2,?2-y1,0.0) AS dy FROM boxes)"
        " WHERE dx*dx+dy*dy<=?3*?3");
    bind(ref, x, y, r);
    int pending = 0, rc;
    double distances[ROWS];
    unsigned char present[ROWS] = {0};
    while ((rc = sqlite3_step(ref)) == SQLITE_ROW) {
        int id = sqlite3_column_int(ref, 0);
        CHECK(id >= 0 && id < ROWS && !present[id]);
        present[id] = 1;
        distances[id] = sqlite3_column_double(ref, 1);
        ++pending;
    }
    CHECK(rc == SQLITE_DONE && !sqlite3_finalize(ref));
    bind(s, x, y, r);
    double last = -1;
    while ((rc = sqlite3_step(s)) == SQLITE_ROW) {
        int id = sqlite3_column_int(s, 0);
        CHECK(id >= 0 && id < ROWS && present[id]);
        if (ranked) CHECK(distances[id] >= last);
        last = distances[id];
        present[id] = 0;
        --pending;
        ++comparisons;
    }
    CHECK(rc == SQLITE_DONE && !pending);
    CHECK(!sqlite3_reset(s) && started == ended);
}

static void grid(const char *schema) {
    exec(schema);
    exec("WITH RECURSIVE grid(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM grid WHERE i<1499)"
         " INSERT INTO boxes SELECT i, i%50-25.125,i%50-24,i/50-15,i/50-14.75 FROM grid");
    sqlite3_stmt *s[2] = {
        prepare("SELECT id FROM boxes WHERE id MATCH qq_intersects(?1,?2,?3)"),
        prepare("SELECT id FROM boxes WHERE id MATCH qq_nearest(?1,?2,?3)")
    };
    for (int i = 0; i < 2; ++i) {
        search(s[i], i, 0, 0, 0);
        search(s[i], i, 0.5, 0.25, 5);
        search(s[i], i, 100, -100, 3);
        search(s[i], i, -9, 4, 12.5);
        search(s[i], i, 20, -7.5, 100);
        bind(s[i], 0, 0, -1);
        CHECK(sqlite3_step(s[i]) == SQLITE_ERROR);
        CHECK(sqlite3_reset(s[i]) == SQLITE_ERROR);
        search(s[i], i, 0, 0, 1);
        bind(s[i], 2, 3, 10);
        CHECK(sqlite3_step(s[i]) == SQLITE_ROW);
        CHECK(!sqlite3_finalize(s[i]) && started == ended);
    }
    exec("DROP TABLE boxes");
}

int main(void) {
    CHECK(sqlite3_libversion_number() == 3055000 && !strcmp(sqlite3_sourceid(), SQLITE_SOURCE_ID));
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!sqlite3_rtree_geometry_callback(db, "qq_intersects", qq_intersects, NULL));
    CHECK(!sqlite3_rtree_query_callback(db, "qq_nearest", score, &started, retire));
    exec("PRAGMA page_size=512");
    grid("CREATE VIRTUAL TABLE boxes USING rtree(id,x0,x1,y0,y1)");
    grid("CREATE VIRTUAL TABLE boxes USING rtree_i32(id,x0,x1,y0,y1)");
    CHECK(branches > 0 && leaves > 0 && started == ended && comparisons > 4 * ROWS);
    exec("CREATE VIRTUAL TABLE t USING rtree(id,x0,x1,y0,y1,z0,z1)");
    exec("INSERT INTO t VALUES (-4,3,5,4,7,0,2),(8,3,5,4,7,1,2)");
    sqlite3_stmt *s = prepare("SELECT id FROM t WHERE id MATCH qq_nearest(0,0,5)");
    CHECK(sqlite3_step(s) == SQLITE_ERROR);
    CHECK(sqlite3_finalize(s) == SQLITE_ERROR);
    s = prepare("SELECT id FROM t WHERE id MATCH qq_nearest(0,0,0,5)");
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_int(s, 0) == -4);
    CHECK(!sqlite3_close_v2(db) && !destroyed);
    CHECK(sqlite3_step(s) == SQLITE_DONE);
    CHECK(!sqlite3_finalize(s));
    CHECK(destroyed == 1 && started > 0 && started == ended);
    printf("PASS %d RTree matches and %d scored traversals\n", comparisons, ended);
    return 0;
}
