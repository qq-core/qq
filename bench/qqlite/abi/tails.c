/* Each invalid SQL prefix is followed by more input. Check where both parsers stop. */
#include <sqlite3.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(e) do { if (!(e)) { fprintf(stderr, "line %d failed %s\n", __LINE__, #e); exit(1); } } while (0)
struct sample {
    const char *input;
    const uint_least16_t *wide;
    size_t end, wide_end;
};

#define MARK(prefix, suffix) {prefix suffix, u##prefix u##suffix, sizeof(prefix)-1, sizeof(u##prefix)/2-1}
static const struct sample samples[] = {
    MARK("SELECT 1 + )", " ignored; SELECT 2"),
    MARK("SELECT '\u6c34\U0001f600' + FROM", " x; SELECT 2"),
    MARK("SELECT 1 AS ;", "SELECT 2"),
    MARK("SELECT x FROM unknown;", " SELECT 2"),
    MARK("SELECT ?0;", " SELECT 2"),
};

int main(void) {
    sqlite3 *db = NULL;
    CHECK(!sqlite3_open(":memory:", &db));
    int failures = 0;
    for (size_t i = 0; i < sizeof samples / sizeof *samples; ++i) {
        const struct sample *x = samples + i;
        const char *tail = NULL;
        const void *wide = NULL;
        sqlite3_stmt *s = NULL;
        int rc = sqlite3_prepare_v2(db, x->input, -1, &s, &tail);
        if (rc != SQLITE_ERROR || s || tail != x->input + x->end) {
            fprintf(stderr, "%s UTF-8 rc %d expected %zu got %td\n",
                    x->input, rc, x->end, tail ? tail - x->input : -1);
            ++failures;
        }
        CHECK(!sqlite3_finalize(s));
        rc = sqlite3_prepare16_v3(db, x->wide, -1, 0, &s, &wide);
        if (rc != SQLITE_ERROR || s || wide != x->wide + x->wide_end) {
            fprintf(stderr, "%s UTF-16 rc %d expected %zu got %td\n",
                    x->input, rc, x->wide_end, wide ? (const uint_least16_t *)wide - x->wide : -1);
            ++failures;
        }
        CHECK(!sqlite3_finalize(s));
    }
    CHECK(!sqlite3_close(db));
    if (failures) return 1;
    puts("PASS syntax and resolution error tails in UTF-8 and UTF-16");
    return 0;
}
