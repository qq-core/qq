/* One chain per process. Fail each open, lookup, creation, setting and decision in turn. */
#undef NDEBUG
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t *Ref;
enum { LIMIT = 16 };
enum { CF, SEC, NAME, SSL, OFFLINE, POLICIES, DATA, CERT = DATA + LIMIT, CERTS = CERT + LIMIT, TRUST, TOTAL };
static uint8_t live[TOTAL], issued[TOTAL];
static int fault, calls, depth, steps, current;
static bool stopped, offline;

__attribute__((constructor)) static void setup(void) {
    const char *s = getenv("QQ_TEST_TLS_CASE");
    const char *n = getenv("QQ_TEST_TLS_DEPTH");
    fault = s ? atoi(s) : 0;
    depth = n ? atoi(n) : 2;
    assert(depth == 1 || depth == 2 || depth == LIMIT);
    steps = 20 + 2 * depth;
    assert(fault >= -1 && fault <= steps + 2);
}

__attribute__((destructor)) static void finish(void) {
    int expected = fault == -1 ? 0 : fault == 0 ? steps : fault <= steps ? fault : steps - 2;
    assert(calls == expected);
    for (int i = 0; i < TOTAL; ++i) assert(!live[i]);
}

static bool failure(void) {
    assert(!stopped && fault >= 0);
    stopped = ++calls == fault;
    return stopped;
}

static Ref acquire(int i) {
    assert(!issued[i]);
    if (failure()) return NULL;
    issued[i] = live[i] = true;
    return &live[i];
}

static void check(Ref obj, int i) {
    assert(obj == &live[i] && live[i]);
}

static void release(Ref obj) {
    assert(live[CF] && live[SEC]);
    for (int i = NAME; i < TOTAL; ++i) {
        if (obj != &live[i]) continue;
        assert(live[i]);
        if (i >= CERT && i < CERTS) assert(!live[CERTS]);
        if (i == SSL || i == OFFLINE) assert(!live[POLICIES]);
        live[i] = false;
        return;
    }
    abort();
}

static Ref string(Ref allocator, const uint8_t *s, int64_t n, uint32_t encoding, uint8_t external) {
    assert(!allocator && encoding == 0x08000100 && !external);
    if (depth == 1) {
        assert(n == 253);
        for (int64_t i = 0; i < n; ++i) assert(s[i] == (i % 64 == 61 ? '.' : 'a'));
    } else {
        assert(n == 16 && memcmp(s, "api.example.test", 16) == 0);
    }
    return acquire(NAME);
}

static Ref ssl(uint8_t server, Ref host) {
    assert(server == 1);
    check(host, NAME);
    return acquire(SSL);
}

static Ref revocation(uint64_t flags) {
    assert(flags == (1 | 2 | 16));  /* Cached OCSP or CRL, without network access. */
    return acquire(OFFLINE);
}

static Ref data(Ref allocator, const uint8_t *s, int64_t n) {
    assert(!allocator && current < depth);
    if (depth == 1) {
        assert(n == 1 && s[0] == 'x');
        return acquire(DATA);
    }
    if (depth == LIMIT) {
        assert(n == 65536 && s[0] == current && s[n - 1] == 'x');
        return acquire(DATA + current);
    }
    /* FNV-1a over the full DER of rsa_leaf and rsa_root in std/_tls_trust_fixtures. */
    bool root = current == 1;
    assert(n == (root ? 764 : 810));
    uint64_t hash = UINT64_C(14695981039346656037);
    for (int64_t i = 0; i < n; ++i) hash = (hash ^ s[i]) * UINT64_C(1099511628211);
    assert(hash == (root ? UINT64_C(0xb070f03b4f31ab70) : UINT64_C(0xb2496365e7b11a4b)));
    return acquire(DATA + current);
}

static Ref certificate(Ref allocator, Ref bytes) {
    assert(!allocator && current < depth);
    check(bytes, DATA + current);
    return acquire(CERT + current++);
}

static Ref array(Ref allocator, Ref *items, int64_t n, Ref callbacks) {
    assert(!allocator && !callbacks);
    if (!issued[POLICIES]) {
        assert(n == 2);
        check(items[0], SSL);
        check(items[1], OFFLINE);
        return acquire(POLICIES);
    }
    assert(n == depth && current == depth);
    for (int i = 0; i < depth; ++i) check(items[i], CERT + i);
    return acquire(CERTS);
}

static int32_t create(Ref chain, Ref policies, Ref *out) {
    check(chain, CERTS);
    check(policies, POLICIES);
    assert(out && !*out);
    *out = acquire(TRUST);
    if (fault == steps + 1) return -50;  /* An error may still transfer a reference. */
    if (fault == steps + 2) {
        live[TRUST] = false;
        *out = NULL;
        return 0;
    }
    return *out ? 0 : -50;
}

static int32_t network(Ref context, uint8_t fetch) {
    check(context, TRUST);
    assert(!fetch && !offline && fault <= steps);
    if (failure()) return -50;
    offline = true;
    return 0;
}

static bool evaluate(Ref context, Ref *error) {
    check(context, TRUST);
    assert(offline && !error && live[CERTS] && live[POLICIES] && live[SSL] && live[OFFLINE]);
    for (int i = 0; i < depth; ++i) assert(live[CERT + i]);
    return !failure();
}

void *qq_test_dlopen(const char *path, int mode) {
    assert(mode == (2 | 4));  /* Darwin RTLD_NOW and RTLD_LOCAL. */
    if (!strcmp(path, "/System/Library/Frameworks/Security.framework/Security")) return acquire(SEC);
    assert(!strcmp(path, "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"));
    return acquire(CF);
}

void *qq_test_dlsym(void *handle, const char *name) {
    static const struct { const char *name; int image; void *fn; } symbols[] = {
        {"CFRelease", CF, release},
        {"CFStringCreateWithBytes", CF, string},
        {"CFArrayCreate", CF, array},
        {"CFDataCreate", CF, data},
        {"SecCertificateCreateWithData", SEC, certificate},
        {"SecPolicyCreateSSL", SEC, ssl},
        {"SecPolicyCreateRevocation", SEC, revocation},
        {"SecTrustCreateWithCertificates", SEC, create},
        {"SecTrustSetNetworkFetchAllowed", SEC, network},
        {"SecTrustEvaluateWithError", SEC, evaluate},
    };
    for (size_t i = 0; i < sizeof(symbols) / sizeof(*symbols); ++i) {
        if (strcmp(name, symbols[i].name)) continue;
        check(handle, symbols[i].image);
        return failure() ? NULL : symbols[i].fn;
    }
    abort();
}

int qq_test_dlclose(void *handle) {
    for (int i = NAME; i < TOTAL; ++i) assert(!live[i]);
    int id = handle == &live[SEC] ? SEC : CF;
    check(handle, id);
    live[id] = false;
    return 0;
}
