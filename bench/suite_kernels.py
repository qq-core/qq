"""Heap-allocating runtime kernels for the benchmark suite."""

C_HEADERS = """\
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
"""
C_ALLOC = C_HEADERS + "#include <stdlib.h>\n"

# The sieve and byte scan accumulate at most 128 matches per byte counter.
HEAP_KERNELS = {
    "sieve": {
        "qq": """\
import std/iter

main() uses io alloc:
 n=10_000_000+(args_len()>>20)
 comp=vec.zeros<byte>(n+1)
 i=2
 while i*i<comp.len:
  if comp[i]==0:
   j=i*i
   step=if i==2: i else: i*2
   while j<comp.len:
    comp[j]=1
    j+=step
  i++
 cnt=0
 parts=iter.chunks(comp[2..],128)
 while parts.next() as part:
  total byte=0
  for c in part: total+=(c==0) as byte
  cnt+=total as uint
 print_u(cnt)
""",
        "c": C_ALLOC + """\
int main(int argc, char **argv) {
    size_t n = 10000000 + (argc >> 20);
    uint8_t *comp = (uint8_t *)calloc(n + 1, 1);
    for (size_t i = 2; i * i <= n; i++) {
        if (!comp[i]) {
            size_t step = i == 2 ? i : i * 2;
            for (size_t j = i * i; j <= n; j += step) comp[j] = 1;
        }
    }
    uint64_t cnt = 0;
    for (size_t start = 2; start <= n; start += 128) {
        size_t end = start + 128 < n + 1 ? start + 128 : n + 1;
        uint8_t total = 0;
        for (size_t k = start; k < end; k++) total += comp[k] == 0;
        cnt += total;
    }
    free(comp);
    printf("%" PRIu64 "\\n", cnt);
    return 0;
}
""",
        "rs": """\
fn main() {
    let n = 10_000_000 + (std::env::args().len() >> 20);
    let mut comp = vec![0u8; n + 1];
    let mut i = 2usize;
    while i * i <= n {
        if comp[i] == 0 {
            let mut j = i * i;
            let step = if i == 2 { i } else { i * 2 };
            while j <= n {
                comp[j] = 1;
                j += step;
            }
        }
        i += 1;
    }
    let mut cnt = 0u64;
    for part in comp[2..].chunks(128) {
        let mut total = 0u8;
        for &c in part { total += (c == 0) as u8; }
        cnt += total as u64;
    }
    println!("{}", cnt);
}
""",
    },
    "quicksort": {
        "qq": """\
_ins_u64(a []uint,lo,hi uint):
 for i in lo+1..hi:
  key=a[i];j=i
  while j>lo&&a[j-1]>key {a[j]=a[j-1];j--}
  a[j]=key

_qs_u64(a []uint,lo,hi uint):
 l=lo;h=hi
 while h-l>16:
  mid=l+((h-l)>>1)
  if a[mid]<a[l] {t=a[l];a[l]=a[mid];a[mid]=t}
  if a[h-1]<a[l] {t=a[l];a[l]=a[h-1];a[h-1]=t}
  if a[h-1]<a[mid] {t=a[mid];a[mid]=a[h-1];a[h-1]=t}
  pivot=a[mid];i=l;j=h-1
  while true:
   while a[i]<pivot: i++
   while a[j]>pivot: j--
   if i>=j: break
   t=a[i];a[i]=a[j];a[j]=t
   i++;j--
  p=j+1
  if p-l<h-p {_qs_u64(a,l,p);l=p}
  else {_qs_u64(a,p,h);h=p}
 _ins_u64(a,l,h)

main() uses io alloc panic:
 n=2_000_000+(args_len()>>20)
 use a=vec.with_cap<uint>(n)
 x=0x123456789abcdef
 for _..n:
  x=x*6364136223846793005+1442695040888963407
  a.push(x)
 _qs_u64(a.as_slice(),0,n)
 sum=a[0]
 for i in 1..n:
  if a[i]<=a[i-1]: trap()
  sum+=a[i]*(i+1)
 print_u(sum)
""",
        "c": C_ALLOC + """\
static void ins_u64(uint64_t *a, size_t lo, size_t hi) {
    for (size_t i = lo + 1; i < hi; i++) {
        uint64_t key = a[i];
        size_t j = i;
        while (j > lo && a[j - 1] > key) { a[j] = a[j - 1]; j--; }
        a[j] = key;
    }
}
static void qs_u64(uint64_t *a, size_t lo, size_t hi) {
    size_t l = lo, h = hi;
    while (h - l > 16) {
        size_t mid = l + ((h - l) >> 1);
        uint64_t t;
        if (a[mid] < a[l]) { t = a[l]; a[l] = a[mid]; a[mid] = t; }
        if (a[h - 1] < a[l]) { t = a[l]; a[l] = a[h - 1]; a[h - 1] = t; }
        if (a[h - 1] < a[mid]) { t = a[mid]; a[mid] = a[h - 1]; a[h - 1] = t; }
        uint64_t pivot = a[mid];
        size_t i = l, j = h - 1;
        for (;;) {
            while (a[i] < pivot) i++;
            while (a[j] > pivot) j--;
            if (i >= j) break;
            t = a[i]; a[i] = a[j]; a[j] = t;
            i++; j--;
        }
        size_t p = j + 1;
        if (p - l < h - p) { qs_u64(a, l, p); l = p; }
        else { qs_u64(a, p, h); h = p; }
    }
    ins_u64(a, l, h);
}
int main(int argc, char **argv) {
    size_t n = 2000000 + (argc >> 20);
    uint64_t *a = (uint64_t *)malloc(n * sizeof(uint64_t));
    uint64_t x = 0x123456789abcdefULL;
    for (size_t i = 0; i < n; i++) {
        x = x * 6364136223846793005ULL + 1442695040888963407ULL;
        a[i] = x;
    }
    qs_u64(a, 0, n);
    uint64_t sum = a[0];
    for (size_t i = 1; i < n; i++) {
        if (a[i] <= a[i - 1]) abort();
        sum += a[i] * (i + 1);
    }
    printf("%" PRIu64 "\\n", sum);
    free(a);
    return 0;
}
""",
        "rs": """\
fn main() {
    let n = 2_000_000 + (std::env::args().len() >> 20);
    let mut a = Vec::with_capacity(n);
    let mut x: u64 = 0x123456789abcdef;
    for _ in 0..n {
        x = x.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        a.push(x);
    }
    a.sort_unstable();
    let mut sum = a[0];
    for i in 1..n {
        assert!(a[i] > a[i - 1]);
        sum = sum.wrapping_add(a[i].wrapping_mul(i as u64 + 1));
    }
    println!("{sum}");
}
""",
    },
    "matmul": {
        "qq": """\
main() uses io alloc:
 n=256+(args_len()>>20)
 nn=n*n
 a=vec.zeros<f64>(nn)
 b=vec.zeros<f64>(nn)
 c=vec.zeros<f64>(nn)
 for i..n:
  for j..n:
   a[i*n+j]=(((i*17+j*31)&255) as f64)*0.00390625
   b[i*n+j]=(((i*13+j*7+5)&255) as f64)*0.00390625
 for i..n:
  row=i*n
  out=c[row..row+n]
  for k..n:
   aik=a[row+k]
   brow=k*n
   right=b[brow..brow+n]
   for j..out.len: out[j]+=aik*right[j]
 sum=0.0
 for i..c.len: sum+=c[i]*((i%251+1) as f64)
 print_u((sum*65536.0) as uint)
""",
        "c": C_ALLOC + """\
int main(int argc, char **argv) {
    size_t n = 256 + (argc >> 20), nn = n * n;
    double *a = (double *)calloc(nn, sizeof(double));
    double *b = (double *)calloc(nn, sizeof(double));
    double *c = (double *)calloc(nn, sizeof(double));
    for (size_t i = 0; i < n; i++) {
        for (size_t j = 0; j < n; j++) {
            a[i * n + j] = (double)((i * 17 + j * 31) & 255) * 0.00390625;
            b[i * n + j] = (double)((i * 13 + j * 7 + 5) & 255) * 0.00390625;
        }
    }
    for (size_t i = 0; i < n; i++) {
        size_t row = i * n;
        double *out = c + row;
        for (size_t k = 0; k < n; k++) {
            double aik = a[row + k];
            const double *right = b + k * n;
            for (size_t j = 0; j < n; j++) out[j] += aik * right[j];
        }
    }
    double sum = 0.0;
    for (size_t i = 0; i < nn; i++) sum += c[i] * (i % 251 + 1);
    printf("%" PRIu64 "\\n", (uint64_t)(sum * 65536.0));
    free(a); free(b); free(c);
    return 0;
}
""",
        "rs": """\
fn main() {
    let n = 256 + (std::env::args().len() >> 20);
    let nn = n * n;
    let mut a = vec![0.0f64; nn];
    let mut b = vec![0.0f64; nn];
    let mut c = vec![0.0f64; nn];
    for i in 0..n {
        for j in 0..n {
            a[i * n + j] = ((i * 17 + j * 31) & 255) as f64 * 0.00390625;
            b[i * n + j] = ((i * 13 + j * 7 + 5) & 255) as f64 * 0.00390625;
        }
    }
    for i in 0..n {
        let row = i * n;
        let out = &mut c[row..row+n];
        for k in 0..n {
            let aik = a[row + k];
            let brow = k * n;
            let right = &b[brow..brow+n];
            for j in 0..out.len() { out[j] += aik * right[j]; }
        }
    }
    let sum: f64 = c.iter().enumerate().map(|(i, x)| x * (i % 251 + 1) as f64).sum();
    println!("{}", (sum * 65536.0) as u64);
}
""",
    },
    "hashmap": {
        "qq": """\
main() uses io alloc:
 n=500_000+(args_len()>>20)
 use m=map.u64_new()
 for i..n: m.set(i*0x9e3779b97f4a7c15+1,i^0x5a5a5a5a)
 sum=0
 for i..n: sum+=m.get((i+125_000)*0x9e3779b97f4a7c15+1) ??0
 print_u(sum)
""",
        "c": C_ALLOC + """\
static inline uint64_t mix64(uint64_t x) {
    uint64_t v = x ^ 0x9e3779b97f4a7c15ULL;
    v = (v ^ (v >> 30)) * 0xbf58476d1ce4e5b9ULL;
    v = (v ^ (v >> 27)) * 0x94d049bb133111ebULL;
    return v ^ (v >> 31);
}
typedef struct { uint8_t *used; uint64_t *keys, *vals; size_t len, cap; } U64Map;
static void map_grow(U64Map *m, size_t nc) {
    uint8_t *nu = (uint8_t *)calloc(nc, 1);
    uint64_t *nk = (uint64_t *)malloc(nc * 8);
    uint64_t *nv = (uint64_t *)malloc(nc * 8);
    size_t mask = nc - 1;
    for (size_t i = 0; i < m->cap; i++) {
        if (!m->used[i]) continue;
        size_t idx = (size_t)mix64(m->keys[i]) & mask;
        while (nu[idx]) idx = (idx + 1) & mask;
        nu[idx] = 1; nk[idx] = m->keys[i]; nv[idx] = m->vals[i];
    }
    free(m->used); free(m->keys); free(m->vals);
    m->used = nu; m->keys = nk; m->vals = nv; m->cap = nc;
}
static inline void map_set(U64Map *m, uint64_t k, uint64_t v) {
    if ((m->len + 1) * 10 >= m->cap * 7) map_grow(m, m->cap < 16 ? 16 : m->cap * 2);
    size_t mask = m->cap - 1, idx = (size_t)mix64(k) & mask;
    while (m->used[idx]) {
        if (m->keys[idx] == k) { m->vals[idx] = v; return; }
        idx = (idx + 1) & mask;
    }
    m->used[idx] = 1; m->keys[idx] = k; m->vals[idx] = v; m->len++;
}
static inline uint64_t map_get(const U64Map *m, uint64_t k) {
    if (!m->cap) return 0;
    size_t mask = m->cap - 1, idx = (size_t)mix64(k) & mask;
    while (m->used[idx]) {
        if (m->keys[idx] == k) return m->vals[idx];
        idx = (idx + 1) & mask;
    }
    return 0;
}
int main(int argc, char **argv) {
    size_t n = 500000 + (argc >> 20);
    U64Map m = {0};
    for (size_t i = 0; i < n; i++) map_set(&m, (uint64_t)i * 0x9e3779b97f4a7c15ULL + 1, i ^ 0x5a5a5a5aULL);
    uint64_t sum = 0;
    for (size_t i = 0; i < n; i++) sum += map_get(&m, (uint64_t)(i + 125000) * 0x9e3779b97f4a7c15ULL + 1);
    free(m.used); free(m.keys); free(m.vals);
    printf("%" PRIu64 "\\n", sum);
    return 0;
}
""",
        "rs": """\
use std::collections::HashMap;
fn main() {
    let n = 500_000 + (std::env::args().len() as u64 >> 20);
    let mut m: HashMap<u64, u64> = HashMap::new();
    for i in 0..n {
        let k = i.wrapping_mul(0x9e3779b97f4a7c15).wrapping_add(1);
        m.insert(k, i ^ 0x5a5a5a5a);
    }
    let mut sum = 0u64;
    for i in 0..n {
        let k = (i + 125_000).wrapping_mul(0x9e3779b97f4a7c15).wrapping_add(1);
        sum = sum.wrapping_add(*m.get(&k).unwrap_or(&0));
    }
    println!("{}", sum);
}
""",
    },
    "byte_scan": {
        "qq": """\
import std/iter

main() uses io alloc:
 n=16_777_216+(args_len()>>20)
 buf=vec.zeros<byte>(n)
 x=0x9e3779b97f4a7c15
 for i..buf.len:
  x=x*6364136223846793005+1442695040888963407
  buf[i]=((x>>56)&127) as byte
 d=0;sp=0;lo=0
 parts=iter.chunks(buf[..],128)
 while parts.next() as part:
  digits byte=0
  spaces byte=0
  lower byte=0
  for c in part:
   digits+=(c-'0'<10) as byte
   spaces+=(c==' ') as byte
   lower+=(c-'a'<26) as byte
  d+=digits as uint
  sp+=spaces as uint
  lo+=lower as uint
 print_u(d|(sp<<22)|(lo<<40))
""",
        "c": C_ALLOC + """\
int main(int argc, char **argv) {
    size_t n = 16777216 + (argc >> 20);
    uint8_t *buf = (uint8_t *)calloc(n, 1);
    uint64_t x = 0x9e3779b97f4a7c15ULL;
    for (size_t i = 0; i < n; i++) {
        x = x * 6364136223846793005ULL + 1442695040888963407ULL;
        buf[i] = (uint8_t)((x >> 56) & 127);
    }
    uint64_t d = 0, sp = 0, lo = 0;
    for (size_t start = 0; start < n; start += 128) {
        size_t end = start + 128 < n ? start + 128 : n;
        uint8_t digits = 0, spaces = 0, lower = 0;
        for (size_t i = start; i < end; i++) {
            uint8_t c = buf[i];
            digits += (uint8_t)(c - '0') < 10;
            spaces += c == ' ';
            lower += (uint8_t)(c - 'a') < 26;
        }
        d += digits;
        sp += spaces;
        lo += lower;
    }
    free(buf);
    printf("%" PRIu64 "\\n", d | (sp << 22) | (lo << 40));
    return 0;
}
""",
        "rs": """\
fn main() {
    let n = 16_777_216 + (std::env::args().len() >> 20);
    let mut buf = vec![0u8; n];
    let mut x: u64 = 0x9e3779b97f4a7c15;
    for b in &mut buf {
        x = x.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        *b = ((x >> 56) & 127) as u8;
    }
    let (mut d, mut sp, mut lo) = (0u64, 0u64, 0u64);
    for part in buf.chunks(128) {
        let (mut digits, mut spaces, mut lower) = (0u8, 0u8, 0u8);
        for &c in part {
            digits += (c.wrapping_sub(b'0') < 10) as u8;
            spaces += (c == b' ') as u8;
            lower += (c.wrapping_sub(b'a') < 26) as u8;
        }
        d += digits as u64;
        sp += spaces as u64;
        lo += lower as u64;
    }
    println!("{}", d | (sp << 22) | (lo << 40));
}
""",
    },
}
