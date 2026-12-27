/* Named data belongs to a connection. Auxiliary data belongs to one function expression. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #x); exit(1); \
} } while (0)

struct owner {
    int drops;
    int value;
};

static void drop(void *p) {
    struct owner *owner = p;
    CHECK(owner && ++owner->drops == 1);
}

struct state {
    sqlite3 *db;
    struct owner aux[32];
    int issued;
};

static struct owner *issue(struct state *state, int value) {
    CHECK(state->issued < 32);
    struct owner *owner = &state->aux[state->issued++];
    CHECK(!owner->drops);
    owner->value = value;
    return owner;
}

static void evaluate(sqlite3_context *ctx, int n, sqlite3_value **argv) {
    struct state *state = sqlite3_user_data(ctx);
    CHECK(n == 2 && state->db == sqlite3_context_db_handle(ctx));
    struct owner *client = sqlite3_get_clientdata(state->db, "Mode");
    CHECK(client && !client->drops && client->value == 6);
    int a = sqlite3_value_int(argv[0]), b = sqlite3_value_int(argv[1]);
    struct owner *prior = sqlite3_get_auxdata(ctx, 0);
    if (prior) CHECK(!prior->drops && prior->value == a);
    struct owner *first = issue(state, a);
    struct owner *second = issue(state, b);
    sqlite3_set_auxdata(ctx, 0, first, drop);
    sqlite3_set_auxdata(ctx, 1, second, drop);
    CHECK(sqlite3_get_auxdata(ctx, 0) == first && sqlite3_get_auxdata(ctx, 1) == second);
    struct owner *last = issue(state, a);
    sqlite3_set_auxdata(ctx, 0, last, drop);
    CHECK(first->drops && sqlite3_get_auxdata(ctx, 0) == last);
    CHECK(sqlite3_get_auxdata(ctx, 1) == second && !second->drops);
    if (a < 0) sqlite3_result_error(ctx, "negative input", -1);
    else sqlite3_result_int(ctx, a + b + client->value);
}

static void retired(struct state *state) {
    CHECK(state->issued > 0);
    for (int i = 0; i < state->issued; ++i) CHECK(state->aux[i].drops == 1);
}

static void functions(sqlite3 *db, struct state *state) {
    CHECK(!sqlite3_create_function(db, "combine", 2, SQLITE_UTF8, state, evaluate, NULL, NULL));
    const char *sql = "WITH src(x) AS (VALUES(1),(2)) SELECT combine(?1,x),combine(7,x) FROM src ORDER BY x";
    sqlite3_stmt *s = NULL;
    CHECK(!sqlite3_prepare_v2(db, sql, -1, &s, NULL));
    CHECK(!sqlite3_bind_int(s, 1, 2) && sqlite3_step(s) == SQLITE_ROW);
    CHECK(sqlite3_column_int(s, 0) == 9 && sqlite3_column_int(s, 1) == 14);
    CHECK(!sqlite3_reset(s));
    retired(state);
    CHECK(!sqlite3_bind_int(s, 1, -1) && sqlite3_step(s) == SQLITE_ERROR);
    CHECK(!strcmp(sqlite3_errmsg(db), "negative input"));
    CHECK(sqlite3_reset(s) == SQLITE_ERROR);
    retired(state);
    CHECK(!sqlite3_bind_int(s, 1, 3));
    for (int i = 1; i <= 2; ++i) {
        CHECK(sqlite3_step(s) == SQLITE_ROW);
        CHECK(sqlite3_column_int(s, 0) == i + 9 && sqlite3_column_int(s, 1) == i + 13);
    }
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_finalize(s));
    retired(state);
}

int main(void) {
    sqlite3 *a = NULL, *b = NULL;
    CHECK(!sqlite3_open(":memory:", &a) && !sqlite3_open(":memory:", &b));
    char name[] = "Mode";
    struct owner initial = {0, 1}, current = {0, 6}, lower = {0, 3}, other = {0, 4};
    CHECK(!sqlite3_get_clientdata(a, name));
    CHECK(!sqlite3_set_clientdata(a, name, &initial, drop));
    name[0] = 'm';
    CHECK(!sqlite3_get_clientdata(a, name));
    CHECK(!sqlite3_set_clientdata(a, name, &lower, drop));
    CHECK(!sqlite3_set_clientdata(b, "Mode", &other, drop));
    CHECK(sqlite3_get_clientdata(a, "Mode") == &initial && sqlite3_get_clientdata(a, "mode") == &lower);
    CHECK(!sqlite3_set_clientdata(a, "Mode", &current, drop) && initial.drops == 1);
    CHECK(!sqlite3_set_clientdata(a, "mode", NULL, NULL) && lower.drops == 1);
    CHECK(!sqlite3_get_clientdata(a, "mode") && sqlite3_get_clientdata(b, "Mode") == &other);
    CHECK(!sqlite3_close(b) && other.drops == 1 && !current.drops);

    struct state state = {.db = a};
    functions(a, &state);
    sqlite3_stmt *s = NULL;
    CHECK(!sqlite3_prepare_v2(a, "SELECT 1", -1, &s, NULL));
    CHECK(sqlite3_close(a) == SQLITE_BUSY && !current.drops);
    CHECK(!sqlite3_close_v2(a) && current.drops == 1);
    CHECK(sqlite3_step(s) == SQLITE_ROW && !sqlite3_finalize(s));
    CHECK(current.drops == 1);
    puts("PASS named connection pointers and independent callback data with reset, error and close");
    return 0;
}
