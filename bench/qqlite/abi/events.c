/* A trace may inspect a statement's SQL and row while the statement is executing. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct logbook {
    sqlite3 *db;
    sqlite3_stmt *stmt;
    const char *expanded;
    char events[64];
    size_t count;
    int row, disable, busy, drops;
};

static void expect_sql(sqlite3_stmt *s, const char *want) {
    char *sql = sqlite3_expanded_sql(s);
    if (!sql || strcmp(sql, want)) {
        fprintf(stderr, "expected [%s], got [%s]\n", want, sql ? sql : "(null)");
        exit(1);
    }
    sqlite3_free(sql);
}

static void release(void *arg) {
    struct logbook *log = arg;
    CHECK(++log->drops == 1);
}

static void reflect(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct logbook *log = sqlite3_user_data(ctx);
    CHECK(argc == 1 && sqlite3_stmt_busy(log->stmt));
    expect_sql(log->stmt, log->expanded);
    sqlite3_result_value(ctx, argv[0]);
}

static int record(unsigned kind, void *arg, void *item, void *data) {
    struct logbook *log = arg;
    if (kind != SQLITE_TRACE_CLOSE) {
        CHECK(item == log->stmt);
        CHECK(sqlite3_db_handle(item) == log->db);
    }
    char event = 0;
    switch (kind) {
    case SQLITE_TRACE_STMT:
        event = 'S';
        CHECK(sqlite3_stmt_busy(item));
        CHECK(data && !strcmp(data, sqlite3_sql(item)));
        expect_sql(item, log->expanded);
        break;
    case SQLITE_TRACE_ROW:
        event = 'R';
        CHECK(sqlite3_column_int(item, 0) == ++log->row);
        if (log->disable) CHECK(!sqlite3_trace_v2(log->db, 0, NULL, NULL));
        break;
    case SQLITE_TRACE_PROFILE:
        event = 'P';
        CHECK(sqlite3_stmt_busy(item) == log->busy);
        CHECK(data && *(const sqlite3_int64 *)data >= 0);
        break;
    case SQLITE_TRACE_CLOSE:
        event = 'C';
        CHECK(item == log->db && !log->drops);
        CHECK(sqlite3_get_clientdata(log->db, "log") == log);
        break;
    default:
        CHECK(0);
    }
    CHECK(log->count + 1 < sizeof log->events);
    log->events[log->count++] = event;
    return 0;
}

static void expect(struct logbook *log, const char *want) {
    if (strcmp(log->events, want)) {
        fprintf(stderr, "expected events %s, got %s\n", want, log->events);
        exit(1);
    }
    memset(log->events, 0, sizeof log->events);
    log->count = 0;
    log->row = 0;
}

static void parameters(sqlite3 *db) {
    const char *sql = "SELECT :a,?3,?1,:a,?2,'?:a',?, ?, ? /* ?1 */";
    sqlite3_stmt *s = NULL;
    CHECK(!sqlite3_prepare_v2(db, sql, -1, &s, NULL));
    CHECK(sqlite3_bind_parameter_count(s) == 6);
    expect_sql(s, "SELECT NULL,NULL,NULL,NULL,NULL,'?:a',NULL, NULL, NULL /* ?1 */");
    CHECK(!sqlite3_bind_text(s, 1, "a'b", -1, SQLITE_STATIC));
    CHECK(!sqlite3_bind_blob(s, 2, "\x0a\0\xff", 3, SQLITE_STATIC));
    CHECK(!sqlite3_bind_int64(s, 3, -3000000000LL));
    CHECK(!sqlite3_bind_double(s, 4, 1.25));
    CHECK(!sqlite3_bind_zeroblob(s, 5, 17));
    CHECK(!sqlite3_bind_text(s, 6, "left\0right", 10, SQLITE_STATIC));
    const char *full = "SELECT 'a''b',-3000000000,'a''b','a''b',x'0a00ff','?:a',1.25, zeroblob(17), 'left' /* ?1 */";
    expect_sql(s, full);
    char *saved = sqlite3_expanded_sql(s);
    CHECK(!sqlite3_clear_bindings(s) && !sqlite3_finalize(s));
    CHECK(saved && !strcmp(saved, full));
    sqlite3_free(saved);
    CHECK(!sqlite3_prepare_v2(db, "SELECT ?1,?2,?3,?4", -1, &s, NULL));
    CHECK(!sqlite3_bind_double(s, 1, 3.141592653589793));
    CHECK(!sqlite3_bind_double(s, 2, -0.0));
    CHECK(!sqlite3_bind_double(s, 3, -1.234567890123456789e-100));
    CHECK(!sqlite3_bind_blob(s, 4, "", 0, SQLITE_STATIC));
    expect_sql(s, "SELECT 3.14159265358979,0.0,-1.23456789012346e-100,x''");
    CHECK(!sqlite3_finalize(s));
}

int main(void) {
    struct logbook log = {0};
    CHECK(!sqlite3_open(":memory:", &log.db));
    parameters(log.db);
    CHECK(!sqlite3_set_clientdata(log.db, "log", &log, release));
    CHECK(!sqlite3_create_function(log.db, "reflect", 1, SQLITE_UTF8, &log, reflect, NULL, NULL));
    unsigned mask = SQLITE_TRACE_STMT | SQLITE_TRACE_PROFILE | SQLITE_TRACE_ROW | SQLITE_TRACE_CLOSE;
    CHECK(!sqlite3_trace_v2(log.db, mask, record, &log));
    const char *sql = "SELECT reflect(?1) UNION ALL SELECT ?1+1";
    log.expanded = "SELECT reflect(1) UNION ALL SELECT 1+1";
    CHECK(!sqlite3_prepare_v2(log.db, sql, -1, &log.stmt, NULL));
    CHECK(sqlite3_close(log.db) == SQLITE_BUSY && !log.drops);
    expect(&log, "C");
    CHECK(!sqlite3_bind_int(log.stmt, 1, 1));
    log.busy = 1;
    CHECK(sqlite3_step(log.stmt) == SQLITE_ROW && !sqlite3_reset(log.stmt));
    expect(&log, "SRP");
    log.busy = 0;
    CHECK(sqlite3_step(log.stmt) == SQLITE_ROW && sqlite3_step(log.stmt) == SQLITE_ROW);
    CHECK(sqlite3_step(log.stmt) == SQLITE_DONE && !sqlite3_reset(log.stmt));
    expect(&log, "SRRP");
    log.disable = 1;
    CHECK(!sqlite3_trace_v2(log.db, SQLITE_TRACE_ROW, record, &log));
    CHECK(sqlite3_step(log.stmt) == SQLITE_ROW && sqlite3_step(log.stmt) == SQLITE_ROW);
    CHECK(!sqlite3_finalize(log.stmt));
    expect(&log, "R");
    log.disable = 0;
    CHECK(!sqlite3_trace_v2(log.db, mask, record, &log));
    log.expanded = "SELECT abs(-9223372036854775808)";
    CHECK(!sqlite3_prepare_v2(log.db, log.expanded, -1, &log.stmt, NULL));
    CHECK(sqlite3_step(log.stmt) == SQLITE_ERROR && sqlite3_finalize(log.stmt) == SQLITE_ERROR);
    expect(&log, "SP");
    log.expanded = "SELECT 1";
    log.busy = 1;
    CHECK(!sqlite3_prepare_v2(log.db, log.expanded, -1, &log.stmt, NULL));
    CHECK(sqlite3_step(log.stmt) == SQLITE_ROW && !sqlite3_close_v2(log.db));
    CHECK(log.drops == 1 && !sqlite3_finalize(log.stmt));
    expect(&log, "SRCP");
    puts("PASS expanded SQL, trace event order, callback replacement and deferred close");
    return 0;
}
