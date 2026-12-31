/* One chain per process. Fail each open, lookup, creation, setting and decision in turn. */
#undef NDEBUG
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t *Ref;
enum { CF, SEC, NAME, SSL, OFFLINE, POLICIES, DATA0, LEAF, DATA1, ROOT, CERTS, TRUST, TOTAL };
static uint8_t live[TOTAL], issued[TOTAL];
static int fault, calls;
static bool stopped, offline;

__attribute__((constructor)) static void setup(void) {
    const char *s = getenv("QQ_TEST_TLS_CASE");
    fault = s ? atoi(s) : 0;
    assert(fault >= -1 && fault <= 26);
}

__attribute__((destructor)) static void finish(void) {
    int expected = fault == -1 ? 0 : fault == 0 ? 24 : fault <= 24 ? fault : 22;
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
        if (i == LEAF || i == ROOT) assert(!live[CERTS]);
        if (i == SSL || i == OFFLINE) assert(!live[POLICIES]);
        live[i] = false;
        return;
    }
    abort();
}

static Ref string(Ref allocator, const uint8_t *s, int64_t n, uint32_t encoding, uint8_t external) {
    assert(!allocator && encoding == 0x08000100 && !external);
    assert(n == 16 && memcmp(s, "api.example.test", 16) == 0);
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
    /* FNV-1a over the full DER of rsa_leaf and rsa_root in std/_tls_trust_fixtures. */
    bool root = issued[DATA0];
    assert(!allocator && n == (root ? 764 : 810));
    uint64_t hash = UINT64_C(14695981039346656037);
    for (int64_t i = 0; i < n; ++i) hash = (hash ^ s[i]) * UINT64_C(1099511628211);
    assert(hash == (root ? UINT64_C(0xb070f03b4f31ab70) : UINT64_C(0xb2496365e7b11a4b)));
    return acquire(root ? DATA1 : DATA0);
}

static Ref certificate(Ref allocator, Ref bytes) {
    assert(!allocator);
    bool root = issued[LEAF];
    check(bytes, root ? DATA1 : DATA0);
    return acquire(root ? ROOT : LEAF);
}

static Ref array(Ref allocator, Ref *items, int64_t n, Ref callbacks) {
    assert(!allocator && n == 2 && !callbacks);
    bool policies = items[0] == &live[SSL];
    check(items[0], policies ? SSL : LEAF);
    check(items[1], policies ? OFFLINE : ROOT);
    return acquire(policies ? POLICIES : CERTS);
}

static int32_t create(Ref chain, Ref policies, Ref *out) {
    check(chain, CERTS);
    check(policies, POLICIES);
    assert(out && !*out);
    *out = acquire(TRUST);
    if (fault == 25) return -50;  /* An error may still transfer a reference. */
    if (fault == 26) {
        live[TRUST] = false;
        *out = NULL;
        return 0;
    }
    return *out ? 0 : -50;
}

static int32_t network(Ref context, uint8_t fetch) {
    check(context, TRUST);
    assert(!fetch && !offline && fault <= 24);
    if (failure()) return -50;
    offline = true;
    return 0;
}

static bool evaluate(Ref context, Ref *error) {
    check(context, TRUST);
    assert(offline && !error && live[LEAF] && live[ROOT] && live[SSL] && live[OFFLINE]);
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
