/* Plan an eponymous table without opening a cursor. Reenter the same module
 * before reading the outer literals again, then keep copies past finalize. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct sample {
    sqlite3_value *copy[2];
    int plans;
};

static sqlite3 *db;
static struct sample frames[2];
static int depth;

static int connect_table(sqlite3 *conn, void *user, int n, const char *const *argv, sqlite3_vtab **out, char **err) {
    (void)user;
    (void)n;
    (void)argv;
    (void)err;
    int rc = sqlite3_declare_vtab(conn, "CREATE TABLE vt(x, y, a TEXT HIDDEN COLLATE NOCASE, b INTEGER HIDDEN)");
    if (rc) return rc;
    *out = calloc(1, sizeof **out);
    return *out ? SQLITE_OK : SQLITE_NOMEM;
}

static int disconnect_table(sqlite3_vtab *v) {
    free(v);
    return SQLITE_OK;
}

static void show(sqlite3_value *v) {
    if (!v) {
        printf(" unavailable");
        return;
    }
    int type = sqlite3_value_type(v);
    printf(" %d:", type);
    if (type == SQLITE_INTEGER) printf("%lld", (long long)sqlite3_value_int64(v));
    if (type == SQLITE_FLOAT) printf("%.17g", sqlite3_value_double(v));
    if (type == SQLITE_TEXT || type == SQLITE_BLOB) {
        const unsigned char *p = type == SQLITE_BLOB ? sqlite3_value_blob(v) : sqlite3_value_text(v);
        int n = sqlite3_value_bytes(v);
        CHECK(!n || p);
        for (int i = 0; i < n; ++i) printf("%02x", (unsigned)p[i]);
    }
}

static void inspect(const char *sql) {
    sqlite3_stmt *stmt = NULL;
    struct sample *s = &frames[depth];
    int previous = s->plans;
    CHECK(sqlite3_prepare_v3(db, sql, -1, 0, &stmt, NULL) == SQLITE_OK && stmt);
    CHECK(s->plans > previous);
    CHECK(!sqlite3_finalize(stmt));
    printf("copies");
    for (int i = 0; i < 2; ++i) {
        show(s->copy[i]);
        sqlite3_value_free(s->copy[i]);
        s->copy[i] = NULL;
    }
    putchar('\n');
}

static int plan(sqlite3_vtab *v, sqlite3_index_info *p) {
    (void)v;
    struct sample *s = &frames[depth];
    ++s->plans;
    int at[] = {-1, -1};
    int mode = sqlite3_vtab_distinct(p);
    sqlite3_value *rhs[2] = {NULL, NULL};
    const char *coll[2] = {NULL, NULL};
    for (int j = 0; j < p->nConstraint; ++j) {
        const struct sqlite3_index_constraint *c = p->aConstraint + j;
        int k = c->iColumn - 2;
        CHECK(c->op == SQLITE_INDEX_CONSTRAINT_EQ && c->usable && k >= 0 && k < 2 && at[k] == -1);
        at[k] = j;
        coll[k] = sqlite3_vtab_collation(p, j);
        CHECK(coll[k]);
        int rc = sqlite3_vtab_rhs_value(p, j, &rhs[k]);
        CHECK(rc == (rhs[k] ? SQLITE_OK : SQLITE_NOTFOUND));
    }
    if (!depth) {
        ++depth;
        inspect("SELECT y FROM vt('inside',x'0001') ORDER BY x DESC");
        --depth;
    }
    CHECK(mode == sqlite3_vtab_distinct(p));
    printf("mode=%d", mode);
    for (int j = 0; j < p->nOrderBy; ++j) printf(" [%d,%d]", p->aOrderBy[j].iColumn, p->aOrderBy[j].desc);
    for (int k = 0; k < 2; ++k) {
        int j = at[k];
        if (j < 0) continue;
        sqlite3_value *again = NULL;
        int rc = sqlite3_vtab_rhs_value(p, j, &again);
        CHECK(rc == (rhs[k] ? SQLITE_OK : SQLITE_NOTFOUND) && again == rhs[k]);
        CHECK(!strcmp(coll[k], sqlite3_vtab_collation(p, j)));
        printf(" %c/%s", 'a' + k, coll[k]);
        show(again);
        sqlite3_value_free(s->copy[k]);
        s->copy[k] = again ? sqlite3_value_dup(again) : NULL;
        CHECK(!again || s->copy[k]);
    }
    putchar('\n');
    return SQLITE_OK;
}

static const sqlite3_module module = {
    .iVersion = 2,
    .xConnect = connect_table,
    .xDisconnect = disconnect_table,
    .xBestIndex = plan
};

int main(void) {
    const char *queries[] = {
        "SELECT x FROM vt(12,'ab')",
        "SELECT x FROM vt(x'00ff',NULL)",
        "SELECT x FROM vt(X'','')",
        "SELECT x FROM vt(-9223372036854775808,-4.75)",
        "SELECT x FROM vt(1+1,?)",
        "SELECT x FROM vt('foo' COLLATE RTRIM,'x' COLLATE NOCASE)",
        "SELECT x FROM vt WHERE a COLLATE RTRIM='C'",
        "SELECT x FROM vt WHERE b=41 AND a=9",
        "SELECT x FROM vt WHERE b=?",
        "SELECT x FROM vt WHERE 'abc'=a",
        "SELECT x FROM vt WHERE a IN ('ab','cd')",
        "SELECT x FROM vt(2) ORDER BY x,y DESC",
        "SELECT x FROM vt(2) GROUP BY x",
        "SELECT DISTINCT x,y FROM vt(2)",
        "SELECT DISTINCT x FROM vt(2) ORDER BY x DESC",
        "SELECT x FROM vt ORDER BY rowid",
    };
    CHECK(!sqlite3_open(":memory:", &db));
    CHECK(!sqlite3_create_module(db, "vt", &module, NULL));
    for (size_t i = 0; i < sizeof queries / sizeof queries[0]; ++i) {
        puts(queries[i]);
        inspect(queries[i]);
    }
    CHECK(!sqlite3_close(db));
    return 0;
}
