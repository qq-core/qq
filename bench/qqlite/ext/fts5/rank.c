/* Bridge the FTS5 function table, opaque contexts and SQLite integer types. */
#include <sqlite3.h>
#include <stddef.h>
#include "rank.h"

struct RankCall {
    const Fts5ExtensionApi *api;
    Fts5Context *fts;
    int argc, column;
    sqlite3_value **argv;
};

static int visit(const Fts5ExtensionApi *api, Fts5Context *fts, void *count) {
    (void)api;
    (void)fts;
    ++*(int64_t *)count;
    return SQLITE_OK;
}

int64_t qq_fts_documents(struct RankCall *c, int32_t phrase) {
    int64_t count = 0;
    int rc = c->api->xQueryPhrase(c->fts, phrase, &count, visit);
    return rc == SQLITE_OK ? count : -rc;
}

int32_t qq_fts_hit(struct RankCall *c, int32_t index) {
    int phrase, offset;
    int rc = c->api->xInst(c->fts, index, &phrase, &c->column, &offset);
    if (rc != SQLITE_OK) return -rc;
    return c->column < 0 || phrase < 0 ? -SQLITE_CORRUPT : phrase;
}

double qq_fts_weight(struct RankCall *c) {
    return c->column < c->argc ? sqlite3_value_double(c->argv[c->column]) : 1.0;
}

static void score(const Fts5ExtensionApi *api, Fts5Context *fts, sqlite3_context *out,
                  int argc, sqlite3_value **argv) {
    struct RankCall call = {api, fts, argc, 0, argv};
    int n = api->xPhraseCount(fts);
    if (n < 0) {
        sqlite3_result_error_code(out, SQLITE_CORRUPT);
        return;
    }
    double *data = api->xGetAuxdata(fts, 0);
    int rc = SQLITE_OK;
    if (!data) {
        data = sqlite3_malloc64((1 + 2ULL * n) * sizeof(double));
        if (!data) {
            sqlite3_result_error_nomem(out);
            return;
        }
        sqlite3_int64 rows = 0, tokens = 0;
        rc = api->xRowCount(fts, &rows);
        if (rc == SQLITE_OK) rc = api->xColumnTotalSize(fts, -1, &tokens);
        if (rc == SQLITE_OK) rc = qq_bm25_init(&call, data, n, rows, tokens);
        /* xSetAuxdata takes ownership even on failure. */
        if (rc == SQLITE_OK) rc = api->xSetAuxdata(fts, data, sqlite3_free);
        else sqlite3_free(data);
    }
    int hits = 0, length = 0;
    double value = 0;
    if (rc == SQLITE_OK) rc = api->xInstCount(fts, &hits);
    if (rc == SQLITE_OK) rc = api->xColumnSize(fts, -1, &length);
    if (rc == SQLITE_OK) rc = qq_bm25(&call, data, n, hits, length, &value);
    if (rc == SQLITE_OK) sqlite3_result_double(out, value);
    else sqlite3_result_error_code(out, rc);
}

int register_qq_bm25(sqlite3 *db) {
    fts5_api *api = NULL;
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, "SELECT fts5(?1)", -1, &s, NULL);
    if (rc == SQLITE_OK) rc = sqlite3_bind_pointer(s, 1, &api, "fts5_api_ptr", NULL);
    if (rc == SQLITE_OK) rc = sqlite3_step(s);
    int end = sqlite3_finalize(s);
    if (rc != SQLITE_ROW) return rc;
    if (end != SQLITE_OK) return end;
    if (!api) return SQLITE_ERROR;
    return api->xCreateFunction(api, "qq_bm25", NULL, score, NULL);
}
