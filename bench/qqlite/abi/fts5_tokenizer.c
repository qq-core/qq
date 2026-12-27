/* Exercise the public FTS5 tokenizer APIs through an ordinary SQLite client. */
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { \
    fprintf(stderr, "line %d failed %s\n", __LINE__, #x); exit(1); \
} } while (0)
#define LENGTH(x) ((int)sizeof(x) - 1)
#define COUNT(x) ((int)(sizeof(x) / sizeof((x)[0])))

typedef int (*Emit)(void *, int, const char *, int, int, int);

static sqlite3_stmt *prepare(sqlite3 *db, const char *query) {
    sqlite3_stmt *s = NULL;
    int rc = sqlite3_prepare_v2(db, query, -1, &s, NULL);
    if (rc) fprintf(stderr, "prepare %d %s for %s\n", rc, sqlite3_errmsg(db), query);
    CHECK(!rc && s);
    return s;
}

static fts5_api *request(sqlite3 *db, const char *type) {
    fts5_api *api = NULL;
    sqlite3_stmt *s = prepare(db, "SELECT fts5(?1)");
    if (type) CHECK(!sqlite3_bind_pointer(s, 1, &api, type, NULL));
    else CHECK(!sqlite3_bind_text(s, 1, "fts5_api_ptr", -1, SQLITE_STATIC));
    CHECK(sqlite3_step(s) == SQLITE_ROW && sqlite3_column_type(s, 0) == SQLITE_NULL);
    CHECK(sqlite3_step(s) == SQLITE_DONE && !sqlite3_finalize(s));
    return api;
}

static fts5_api *connect(sqlite3 **db) {
    CHECK(!sqlite3_open(":memory:", db));
    CHECK(!request(*db, "fts5_api_PTR") && !request(*db, "fts5_api_ptr_more"));
    CHECK(!request(*db, NULL));
    fts5_api *api = request(*db, "fts5_api_ptr");
    CHECK(api && api->iVersion == 3 && api == request(*db, "fts5_api_ptr"));
    CHECK(api->xCreateTokenizer && api->xCreateTokenizer_v2 && api->xFindTokenizer && api->xFindTokenizer_v2);
    return api;
}

typedef struct {
    fts5_tokenizer v1;
    fts5_tokenizer_v2 *v2;
    void *one, *two;
} Pair;

static Pair find(fts5_api *api, const char *name) {
    Pair p = {0};
    CHECK(!api->xFindTokenizer(api, name, &p.one, &p.v1));
    CHECK(!api->xFindTokenizer_v2(api, name, &p.two, &p.v2));
    CHECK(p.v1.xCreate && p.v1.xDelete && p.v1.xTokenize);
    CHECK(p.v2 && p.v2->xCreate && p.v2->xDelete && p.v2->xTokenize);
    return p;
}

static void absent(fts5_api *api, const char *name) {
    Pair p = find(api, "ascii");
    CHECK(api->xFindTokenizer(api, name, &p.one, &p.v1) == SQLITE_ERROR);
    CHECK(!p.one && !p.v1.xCreate && !p.v1.xDelete && !p.v1.xTokenize);
    CHECK(api->xFindTokenizer_v2(api, name, &p.two, &p.v2) == SQLITE_ERROR);
    CHECK(!p.two && !p.v2);
}

typedef struct {
    int flags, offset, end, size;
    unsigned char text[96];
} Token;

typedef struct {
    Token tokens[40];
    int count, input, stop, code;
} Output;

static int collect(void *context, int flags, const char *text, int size, int start, int end) {
    Output *o = context;
    CHECK(o && text && size > 0 && size <= (int)sizeof(o->tokens[0].text));
    CHECK(0 <= start && start <= end && end <= o->input);
    CHECK(o->count >= 0 && o->count < COUNT(o->tokens));
    CHECK(o->stop == 0 || o->count < o->stop);
    Token *t = &o->tokens[o->count++];
    t->flags = flags;
    t->offset = start;
    t->end = end;
    t->size = size;
    memcpy(t->text, text, (size_t)size);
    return o->count == o->stop ? o->code : SQLITE_OK;
}

static void show(const Output *o) {
    printf(" tokens=%d", o->count);
    for (int i = 0; i < o->count; ++i) {
        const Token *t = &o->tokens[i];
        printf(" %d/%d-%d/", t->flags, t->offset, t->end);
        for (int j = 0; j < t->size; ++j) printf("%02x", t->text[j]);
    }
}

static int tokenize(Pair *p, int version, const char **args, int argc, int flags,
                    const char *text, int size, const char *locale, int length, Output *o) {
    Fts5Tokenizer *tokenizer = NULL;
    int rc = version == 1 ? p->v1.xCreate(p->one, args, argc, &tokenizer)
                          : p->v2->xCreate(p->two, args, argc, &tokenizer);
    if (rc) return rc;
    CHECK(tokenizer);
    o->input = size;
    if (version == 1) {
        rc = p->v1.xTokenize(tokenizer, o, flags, text, size, collect);
        p->v1.xDelete(tokenizer);
    } else {
        rc = p->v2->xTokenize(tokenizer, o, flags, text, size, locale, length, collect);
        p->v2->xDelete(tokenizer);
    }
    return rc;
}

static void same(const Output *a, const Output *b) {
    CHECK(a->count == b->count);
    for (int i = 0; i < a->count; ++i) {
        const Token *x = &a->tokens[i], *y = &b->tokens[i];
        CHECK(x->flags == y->flags && x->offset == y->offset && x->end == y->end && x->size == y->size);
        CHECK(!memcmp(x->text, y->text, (size_t)x->size));
    }
}

static void builtin(fts5_api *api, const char *name, const char **args, int argc) {
    Pair p = find(api, name);
    int modern = !strcmp(name, "PoRTeR");
    CHECK(p.v2->iVersion == (modern ? 2 : 0));
    CHECK((modern ? p.two : p.one) == api && (modern ? p.one : p.two) != api);
    CHECK(p.v2 == find(api, name).v2);
    const char text[] = "Runners running Caf\xc3\xa9 X-Ray \xc3\x96\0cat";
    const char locale[] = {'f','r','-','C','A'};
    int flags[] = {FTS5_TOKENIZE_DOCUMENT, FTS5_TOKENIZE_QUERY, FTS5_TOKENIZE_QUERY | FTS5_TOKENIZE_PREFIX,
                   FTS5_TOKENIZE_AUX};
    for (int i = 0; i < COUNT(flags); ++i) {
        Output a = {0}, b = {0};
        CHECK(!tokenize(&p, 1, args, argc, flags[i], text, LENGTH(text), NULL, 0, &a));
        CHECK(!tokenize(&p, 2, args, argc, flags[i], text, LENGTH(text), locale, sizeof locale, &b));
        same(&a, &b);
        printf("builtin %s args=%d v=%d flags=%d", name, argc, p.v2->iVersion, flags[i]);
        show(&a);
        puts("");
    }
    int codes[] = {SQLITE_ABORT, SQLITE_DONE};
    for (int i = 0; i < COUNT(codes); ++i) {
        Output a = {.stop=2, .code=codes[i]}, b = a;
        int rc = tokenize(&p, 1, args, argc, 4, text, LENGTH(text), NULL, 0, &a);
        CHECK(rc == tokenize(&p, 2, args, argc, 4, text, LENGTH(text), NULL, 0, &b));
        same(&a, &b);
        CHECK(a.count == 2 && (codes[i] == SQLITE_DONE || rc == SQLITE_ABORT));
        printf("callback %s args=%d stop=%d rc=%d count=%d\n", name, argc, codes[i], rc, a.count);
    }
    for (int i = 1; i <= 2; ++i) {
        Output o = {0};
        CHECK(!tokenize(&p, i, args, argc, 8, "", 0, NULL, 0, &o) && !o.count);
        const char *bad[] = {"no_such_option"};
        CHECK(tokenize(&p, i, bad, 1, 8, text, LENGTH(text), NULL, 0, &o) == SQLITE_ERROR);
        CHECK(!o.count);
    }
}

static void builtins(void) {
    sqlite3 *db;
    fts5_api *api = connect(&db);
    Pair a = find(api, NULL), b = find(api, "unicode61");
    CHECK(a.v2 == b.v2 && a.one == b.one && a.two == b.two && a.v1.xCreate == b.v1.xCreate);
    absent(api, "");
    absent(api, "unicode6");
    absent(api, "no_such_tokenizer");
    const char *names[] = {"UnICode61", "ASCii", "triGRAM", "PoRTeR"};
    const char *opts[4][4] = {{"remove_diacritics", "2", "tokenchars", "-"}, {"tokenchars", "-"},
                              {"case_sensitive", "1"}, {"ascii", "tokenchars", "-"}};
    int counts[] = {4, 2, 2, 3};
    for (int i = 0; i < COUNT(names); ++i) {
        builtin(api, names[i], NULL, 0);
        builtin(api, names[i], opts[i], counts[i]);
    }
    CHECK(!sqlite3_close(db));
    puts("PASS token lookup, typed pointer requests, options and callback stops");
}

typedef struct {
    char order[12];
    int size;
} History;

typedef struct {
    History *history;
    char id;
    int created, deleted, refused, destroyed, calls, flags, locales;
    int length;
    char last[40];
} Owner;

typedef struct {
    Owner *owner;
    int calls;
} Instance;

static int create(void *data, const char **argv, int argc, Fts5Tokenizer **out) {
    Owner *owner = data;
    CHECK(owner && !owner->destroyed);
    *out = NULL;
    if (argc != 1 || strcmp(argv[0], "split")) {
        ++owner->refused;
        return SQLITE_CONSTRAINT;
    }
    Instance *p = sqlite3_malloc(sizeof *p);
    CHECK(p);
    *p = (Instance){owner, 0};
    ++owner->created;
    *out = (Fts5Tokenizer *)p;
    return SQLITE_OK;
}

static void discard(Fts5Tokenizer *tokenizer) {
    Instance *p = (Instance *)tokenizer;
    CHECK(p && p->owner && !p->owner->destroyed && p->owner->deleted < p->owner->created);
    ++p->owner->deleted;
    sqlite3_free(p);
}

static void retire(void *data) {
    Owner *owner = data;
    CHECK(owner && !owner->destroyed && owner->created == owner->deleted);
    History *h = owner->history;
    CHECK(h->size + 1 < COUNT(h->order));
    h->order[h->size++] = owner->id;
    h->order[h->size] = 0;
    ++owner->destroyed;
}

static int split(Fts5Tokenizer *tokenizer, void *ctx, int flags, const char *text, int size,
                 const char *locale, int length, Emit emit) {
    Instance *p = (Instance *)tokenizer;
    CHECK(p && p->owner && !p->owner->destroyed);
    Owner *owner = p->owner;
    ++p->calls;
    ++owner->calls;
    owner->flags = flags;
    CHECK(length >= 0 && length <= COUNT(owner->last));
    CHECK(locale || !length);
    if (length) {
        ++owner->locales;
        memcpy(owner->last, locale, (size_t)length);
    }
    owner->length = length;
    int i = 0;
    while (i < size) {
        if (text[i] == ' ') {
            ++i;
            continue;
        }
        int start = i;
        while (i < size && text[i] != ' ') ++i;
        int rc = emit(ctx, 0, text + start, i - start, start, i);
        if (rc) return rc;
        if (i - start == 4 && !memcmp(text + start, "blue", 4)) {
            rc = emit(ctx, FTS5_TOKEN_COLOCATED, "azure", 5, start, i);
            if (rc) return rc;
        }
    }
    return SQLITE_OK;
}

static int legacy(Fts5Tokenizer *t, void *ctx, int flags, const char *text, int size, Emit emit) {
    return split(t, ctx, flags, text, size, NULL, 0, emit);
}

static void register_one(fts5_api *api, Owner *owner, char *name, int modern) {
    if (modern) {
        fts5_tokenizer_v2 methods = {2, create, discard, split};
        CHECK(!api->xCreateTokenizer_v2(api, name, owner, &methods, retire));
        methods = (fts5_tokenizer_v2){0};
    } else {
        fts5_tokenizer methods = {create, discard, legacy};
        CHECK(!api->xCreateTokenizer(api, name, owner, &methods, retire));
        methods = (fts5_tokenizer){0};
    }
    name[0] = '!';
}

static void exercise(Pair *p, Owner *owner, int modern) {
    const char *args[] = {"split"};
    const char text[] = "blue lit\0up";
    const char locale[] = {'f','r','-','C','A'};
    CHECK(p->v2->iVersion == (modern ? 2 : 0));
    if (modern) {
        CHECK(p->two == owner && p->one && p->one != owner);
        CHECK(p->v2->xCreate == create && p->v2->xDelete == discard && p->v2->xTokenize == split);
    } else {
        CHECK(p->one == owner && p->two && p->two != owner);
        CHECK(p->v1.xCreate == create && p->v1.xDelete == discard && p->v1.xTokenize == legacy);
    }
    int before = owner->created, failed = owner->refused;
    for (int i = 1; i <= 2; ++i) {
        Output o = {0};
        int n = sizeof locale;
        CHECK(!tokenize(p, i, args, 1, 3, text, LENGTH(text), locale, n, &o));
        CHECK(owner->flags == 3 && owner->length == (modern && i == 2 ? n : 0));
        if (owner->length) CHECK(!memcmp(owner->last, locale, (size_t)n));
        CHECK(o.count == 3 && o.tokens[1].flags == FTS5_TOKEN_COLOCATED);
        CHECK(o.tokens[2].size == 6 && !memcmp(o.tokens[2].text, "lit\0up", 6));
        printf("custom %c interface=%d locale=%d", owner->id, i, owner->length);
        show(&o);
        puts("");
        Output stop = {.stop=2, .code=SQLITE_INTERRUPT};
        CHECK(tokenize(p, i, args, 1, 8, text, LENGTH(text), NULL, 0, &stop) == SQLITE_INTERRUPT);
        CHECK(stop.count == 2 && owner->flags == 8 && owner->length == 0);
        CHECK(tokenize(p, i, NULL, 0, 1, text, LENGTH(text), NULL, 0, &o) == SQLITE_CONSTRAINT);
    }
    CHECK(owner->created == before + 4 && owner->deleted == owner->created && owner->refused == failed + 2);
}

static void registrations(void) {
    sqlite3 *db, *other;
    fts5_api *api = connect(&db), *second = connect(&other);
    CHECK(api != second);
    History h = {0};
    Owner old = {.history=&h, .id='a'}, next = {.history=&h, .id='b'};
    Owner rejected = {.history=&h, .id='x'}, mask = {.history=&h, .id='c'};
    char name[] = "Sample";
    register_one(api, &old, name, 0);
    Pair saved = find(api, "SAmPLE");
    exercise(&saved, &old, 0);
    absent(second, "sample");
    fts5_tokenizer_v2 invalid = {3, create, discard, split};
    CHECK(api->xCreateTokenizer_v2(api, "sAmPle", &rejected, &invalid, retire) == SQLITE_ERROR);
    CHECK(!rejected.destroyed && find(api, "sample").v2 == saved.v2);
    char alias[] = "sample";
    register_one(api, &next, alias, 1);
    CHECK(!old.destroyed);
    Pair current = find(api, "Sample");
    CHECK(saved.v2 != current.v2);
    exercise(&current, &next, 1);
    Pair porter = find(api, "porter");
    const char *parent[] = {"sample", "split"};
    const char locale[] = {'i','t'};
    Output nested = {0};
    CHECK(!tokenize(&porter, 2, parent, 2, 4, "blue running", 12, locale, sizeof locale, &nested));
    CHECK(next.length == 2 && !memcmp(next.last, locale, 2) && nested.count == 3);
    printf("nested porter locale=%d", next.length);
    show(&nested);
    puts("");
    exercise(&saved, &old, 0);
    Pair original = find(api, NULL);
    char rename[] = "unicode61";
    register_one(api, &mask, rename, 1);
    CHECK(find(api, "Unicode61").two == &mask && find(api, NULL).v2 == original.v2);
    CHECK(find(second, "Unicode61").one == second);
    CHECK(!sqlite3_close(other));
    sqlite3_stmt *hold = prepare(db, "SELECT 1");
    CHECK(!sqlite3_close_v2(db) && !h.size);
    CHECK(sqlite3_step(hold) == SQLITE_ROW && !sqlite3_finalize(hold));
    CHECK(!strcmp(h.order, "cba") && !rejected.destroyed);
    printf("PASS registrations legacy=%d v2=%d failures=%d destroyed=%s\n", old.created, next.created,
           old.refused + next.refused, h.order);
}

typedef struct {
    int expected, count;
} LongToken;

static int long_bytes(void *ctx, int flags, const char *text, int n, int lo, int hi) {
    LongToken *t = ctx;
    CHECK(t->count++ == 0 && flags == 0 && text && lo == 0 && hi == t->expected);
    CHECK(n == t->expected && text[0] == 'a' && text[n - 1] == 'z');
    return SQLITE_OK;
}

static int empty_bytes(void *ctx, int flags, const char *text, int n, int lo, int hi) {
    int *count = ctx;
    CHECK(flags == 0 && text && n == 0 && lo == *count * 3 && hi == lo + 2);
    ++*count;
    return SQLITE_OK;
}

static void lengths(void) {
    sqlite3 *db;
    fts5_api *api = connect(&db);
    Fts5Tokenizer *t = NULL;
    char text[32769];
    memset(text, 'A', sizeof text);
    text[sizeof text - 1] = 'Z';
    const char *names[] = {"ascii", "unicode61", "porter"};
    for (int i = 0; i < COUNT(names); ++i) {
        Pair p = find(api, names[i]);
        CHECK(!p.v2->xCreate(p.two, NULL, 0, &t));
        LongToken token = {.expected = sizeof text};
        CHECK(!p.v2->xTokenize(t, &token, FTS5_TOKENIZE_DOCUMENT, text, sizeof text, NULL, 0, long_bytes));
        CHECK(token.count == 1);
        p.v2->xDelete(t);
    }

    Pair unicode = find(api, "unicode61");
    const char *opts[] = {"categories", "M*"};
    t = NULL;
    CHECK(!unicode.v1.xCreate(unicode.one, opts, COUNT(opts), &t));
    const char input[] = "\xcc\x81 \xcc\x81";
    int empty = 0;
    CHECK(!unicode.v1.xTokenize(t, &empty, FTS5_TOKENIZE_DOCUMENT, input, LENGTH(input), empty_bytes));
    CHECK(empty == 2);
    unicode.v1.xDelete(t);
    CHECK(!sqlite3_close(db));
    puts("PASS direct token byte lengths and empty data");
}

int main(void) {
    builtins();
    registrations();
    lengths();
    return 0;
}
