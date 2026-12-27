/* Start and join the worker inside a scalar call. This places interruption
 * inside sqlite3_step without timers, sleeps or a race with sqlite3_close. */
#include <sqlite3.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct session {
    sqlite3 *db;
    int stops;
};

static void *interrupt(void *db) {
    sqlite3_interrupt(db);
    return NULL;
}

static void stop(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    struct session *s = sqlite3_user_data(ctx);
    CHECK(argc == 1 && s->db == sqlite3_context_db_handle(ctx));
    CHECK(!sqlite3_is_interrupted(s->db));
    pthread_t worker;
    CHECK(!pthread_create(&worker, NULL, interrupt, s->db));
    CHECK(!pthread_join(worker, NULL));
    CHECK(sqlite3_is_interrupted(s->db));
    ++s->stops;
    sqlite3_result_value(ctx, args[0]);
}

static sqlite3_stmt *prepare(sqlite3 *db, const char *sql) {
    sqlite3_stmt *stmt = NULL;
    CHECK(!sqlite3_prepare_v2(db, sql, -1, &stmt, NULL));
    return stmt;
}

static void total(sqlite3_stmt *s) {
    CHECK(sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == 6);
    CHECK(sqlite3_step(s) == SQLITE_DONE);
    CHECK(!sqlite3_reset(s));
}

int main(void) {
    struct session state = {0};
    CHECK(!sqlite3_open(":memory:", &state.db));
    sqlite3 *db = state.db;
    CHECK(!sqlite3_create_function(db, "stop", 1, SQLITE_UTF8, &state, stop, NULL, NULL));
    CHECK(!sqlite3_exec(db, "CREATE TABLE t(x); INSERT INTO t VALUES(1),(2),(3)", NULL, NULL, NULL));
    sqlite3_stmt *sum = prepare(db, "SELECT sum(x) FROM t");
    sqlite3_stmt *rows = prepare(db, "SELECT x FROM t ORDER BY x");
    sqlite3_stmt *active = prepare(db, "SELECT sum(stop(x)) FROM t");

    /* A pending reader keeps the interrupt in effect for other statements. */
    CHECK(sqlite3_step(rows) == SQLITE_ROW && sqlite3_column_int(rows, 0) == 1);
    CHECK(sqlite3_step(active) == SQLITE_INTERRUPT && state.stops == 1);
    CHECK(sqlite3_finalize(active) == SQLITE_INTERRUPT);
    CHECK(sqlite3_step(sum) == SQLITE_INTERRUPT);
    CHECK(sqlite3_reset(sum) == SQLITE_INTERRUPT);
    CHECK(sqlite3_step(rows) == SQLITE_INTERRUPT);
    CHECK(sqlite3_reset(rows) == SQLITE_INTERRUPT);
    total(sum);
    CHECK(!sqlite3_is_interrupted(db));

    /* Interrupting a writer also rolls back an earlier successful insert. */
    CHECK(!sqlite3_exec(db, "BEGIN; INSERT INTO t VALUES(9)", NULL, NULL, NULL));
    sqlite3_stmt *write = prepare(db, "UPDATE t SET x=stop(x+1)");
    CHECK(sqlite3_step(write) == SQLITE_INTERRUPT && state.stops == 2);
    CHECK(sqlite3_finalize(write) == SQLITE_INTERRUPT);
    CHECK(sqlite3_get_autocommit(db));
    total(sum);
    sqlite3_interrupt(db);
    total(sum);
    CHECK(!sqlite3_finalize(rows));
    CHECK(!sqlite3_finalize(sum));
    CHECK(!sqlite3_close(db));
    puts("PASS cross-thread interrupt, overlapping readers, transaction rollback and statement reuse");
    return 0;
}
