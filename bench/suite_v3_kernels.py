"""Programs for the extended runtime comparisons."""

PAR_MIX_QQ = """\
import std/par
import std/str

_work(lo,hi uint,out const *par.Shared<sync.Atomic>) uses sync:
 acc=0
 for i in lo..hi:
  x=i+0x9e3779b97f4a7c15
  x=(x^(x>>30))*0xbf58476d1ce4e5b9
  x=(x^(x>>27))*0x94d049bb133111eb
  acc+=x^(x>>31)
 _=out.as_ref().add(acc)

main() int uses io alloc sync:
 n=1800000000+(args_len()>>20)
 if args_len()<2: return 2
 nw=str.parse_u64_strict(arg(1)) !_: return 2
 if nw==0||nw > 4096: return 2
 p=sync.pool_new(nw) !_: return 1
 acc=par.shared(sync.atomic(0))
 par.for_each(&p,n,acc.clone(),_work)
 print_u(acc.as_ref().load())
 0
"""

PAR_RS = """\
use std::sync::atomic::{AtomicU64, Ordering};
fn main() {
    let n: u64 = 1_800_000_000 + ((std::env::args().len() as u64) >> 20);
    let nw: u64 = std::env::args().nth(1).unwrap().parse().unwrap();
    assert!((1..=4096).contains(&nw));
"""

PAR_GO = """\
package main
import ("fmt"; "os"; "runtime"; "strconv"; "sync"; "sync/atomic")
func main() {
    n := uint64(1800000000) + (uint64(len(os.Args)) >> 20)
    nw, err := strconv.ParseUint(os.Args[1], 10, 64)
    if err != nil || nw < 1 || nw > 4096 { os.Exit(2) }
    runtime.GOMAXPROCS(int(nw))
"""

PAR_C = """\
#include <inttypes.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
static long workers(int argc, char **argv) {
    if (argc < 2) exit(2);
    char *end;
    long nw = strtol(argv[1], &end, 10);
    if (*end || nw < 1 || nw > 4096) exit(2);
    return nw;
}
"""

PAR_C_FINISH = """\
        if (i > 0 && pthread_create(&ths[i], NULL, work, &ts[i])) return 1;
    }
    work(&ts[0]);
    uint64_t out = ts[0].res;
    for (long i = 1; i < nw; i++) {
        if (pthread_join(ths[i], NULL)) return 1;
        out += ts[i].res;
    }
    printf("%" PRIu64 "\\n", out);
    free(ths); free(ts);
    return 0;
}
"""

PARALLEL = {
    "par_mix": {
        "desc": "1.8B iterations, qq dynamic par.for_each vs static splits in C/Rust/Go",
        "qq": PAR_MIX_QQ,
        "rs": PAR_RS + """\
    let out = AtomicU64::new(0);
    let base = n / nw;
    let rem = n % nw;
    std::thread::scope(|s| {
        let mut cur = 0u64;
        for i in 0..nw {
            let lo = cur;
            let hi = lo + base + u64::from(i < rem);
            cur = hi;
            let o = &out;
            s.spawn(move || {
                let mut acc: u64 = 0;
                for j in lo..hi {
                    let mut x = j.wrapping_add(0x9e3779b97f4a7c15);
                    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
                    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
                    acc = acc.wrapping_add(x ^ (x >> 31));
                }
                o.fetch_add(acc, Ordering::Relaxed);
            });
        }
    });
    println!("{}", out.load(Ordering::Relaxed));
}
""",
        "go": PAR_GO + """\
    var out atomic.Uint64
    var wg sync.WaitGroup
    base, rem, cur := n/nw, n%nw, uint64(0)
    for i := uint64(0); i < nw; i++ {
        lo := cur; step := base; if i < rem { step++ }; hi := lo + step; cur = hi
        wg.Add(1)
        go func(lo, hi uint64) {
            defer wg.Done()
            acc := uint64(0)
            for j := lo; j < hi; j++ {
                x := j + 0x9e3779b97f4a7c15
                x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9
                x = (x ^ (x >> 27)) * 0x94d049bb133111eb
                acc += x ^ (x >> 31)
            }
            out.Add(acc)
        }(lo, hi)
    }
    wg.Wait()
    fmt.Println(out.Load())
}
""",
        "c": PAR_C + """\
typedef struct { uint64_t lo, hi, res; } Task;
static void *work(void *p) {
    Task *t = (Task *)p;
    uint64_t acc = 0;
    for (uint64_t i = t->lo; i < t->hi; i++) {
        uint64_t x = i + 0x9e3779b97f4a7c15ULL;
        x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
        x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
        acc += x ^ (x >> 31);
    }
    t->res = acc;
    return NULL;
}
int main(int argc, char **argv) {
    uint64_t n = 1800000000ULL + ((uint64_t)argc >> 20);
    long nw = workers(argc, argv);
    Task *ts = calloc((size_t)nw, sizeof(Task));
    pthread_t *ths = calloc((size_t)nw, sizeof(pthread_t));
    if (!ts || !ths) return 1;
    uint64_t base = n / (uint64_t)nw, rem = n % (uint64_t)nw, cur = 0;
    for (long i = 0; i < nw; i++) {
        ts[i].lo = cur; ts[i].hi = cur + base + ((uint64_t)i < rem); cur = ts[i].hi;
""" + PAR_C_FINISH,
    },
    "par_mix_dyn": {
        "desc": "1.8B iterations, dynamic chunks, one range for a single worker, runtime-specific reduction",
        "qq": PAR_MIX_QQ,
        "rs": PAR_RS + """\
    let mut chunk = n / (nw * 16);
    if nw == 1 || chunk < 4096 { chunk = (n - 1) / nw + 1; }
    let next = AtomicU64::new(0);
    let out = AtomicU64::new(0);
    std::thread::scope(|s| {
        for _ in 0..nw {
            let nx = &next;
            let o = &out;
            s.spawn(move || {
                let mut acc: u64 = 0;
                loop {
                    let lo = nx.fetch_add(chunk, Ordering::Relaxed);
                    if lo >= n { break; }
                    let hi = (lo + chunk).min(n);
                    for j in lo..hi {
                        let mut x = j.wrapping_add(0x9e3779b97f4a7c15);
                        x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
                        x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
                        acc = acc.wrapping_add(x ^ (x >> 31));
                    }
                }
                o.fetch_add(acc, Ordering::Relaxed);
            });
        }
    });
    println!("{}", out.load(Ordering::Relaxed));
}
""",
        "go": PAR_GO + """\
    chunk := n / (nw * 16)
    if nw == 1 || chunk < 4096 { chunk = (n - 1) / nw + 1 }
    var next, out atomic.Uint64
    var wg sync.WaitGroup
    for i := uint64(0); i < nw; i++ {
        wg.Add(1)
        go func() {
            defer wg.Done()
            acc := uint64(0)
            for {
                lo := next.Add(chunk) - chunk
                if lo >= n { break }
                hi := lo + chunk
                if hi > n { hi = n }
                for j := lo; j < hi; j++ {
                    x := j + 0x9e3779b97f4a7c15
                    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9
                    x = (x ^ (x >> 27)) * 0x94d049bb133111eb
                    acc += x ^ (x >> 31)
                }
            }
            out.Add(acc)
        }()
    }
    wg.Wait()
    fmt.Println(out.Load())
}
""",
        "c": PAR_C + """\
typedef struct {
    _Atomic uint64_t next;
    uint64_t pad[7];
    uint64_t n, chunk;
} Shared;
typedef struct { Shared *sh; uint64_t res; } Task;
static void *work(void *p) {
    Task *t = (Task *)p;
    Shared *sh = t->sh;
    uint64_t n = sh->n, chunk = sh->chunk, acc = 0;
    for (;;) {
        uint64_t lo = atomic_fetch_add_explicit(&sh->next, chunk, memory_order_relaxed);
        if (lo >= n) break;
        uint64_t hi = lo + chunk;
        if (hi > n) hi = n;
        for (uint64_t i = lo; i < hi; i++) {
            uint64_t x = i + 0x9e3779b97f4a7c15ULL;
            x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
            x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
            acc += x ^ (x >> 31);
        }
    }
    t->res = acc;
    return NULL;
}
int main(int argc, char **argv) {
    uint64_t n = 1800000000ULL + ((uint64_t)argc >> 20);
    long nw = workers(argc, argv);
    uint64_t chunk = n / ((uint64_t)nw * 16ULL);
    if (nw == 1 || chunk < 4096ULL) chunk = (n - 1ULL) / (uint64_t)nw + 1ULL;
    Shared sh = { .next = 0, .n = n, .chunk = chunk };
    Task *ts = calloc((size_t)nw, sizeof(Task));
    pthread_t *ths = calloc((size_t)nw, sizeof(pthread_t));
    if (!ts || !ths) return 1;
    for (long i = 0; i < nw; i++) {
        ts[i].sh = &sh;
""" + PAR_C_FINISH,
    },
}

EXTRA = {
    **PARALLEL,
    "div_mix": {
        "desc": "Constant divisors 10, 7 and 1000003 over 100M iterations",
        "qq": """\
main() uses io:
 n=100000000+(args_len()>>20)
 acc=0x123456789abcdef
 for i..n: acc+=(i+acc)/10+(acc%7)+(i/1000003)
 print_u(acc)
""",
        "rs": """\
fn main() {
    let n = 100_000_000u64 + ((std::env::args().len() as u64) >> 20);
    let mut acc: u64 = 0x123456789abcdef;
    for i in 0..n {
        acc = acc.wrapping_add(i.wrapping_add(acc) / 10).wrapping_add(acc % 7).wrapping_add(i / 1_000_003);
    }
    println!("{acc}");
}
""",
        "go": """\
package main
import ("fmt"; "os")
func main() {
    n := uint64(100000000) + (uint64(len(os.Args)) >> 20)
    acc := uint64(0x123456789abcdef)
    for i := uint64(0); i < n; i++ {
        acc += (i + acc)/10 + (acc%7) + (i/1000003)
    }
    fmt.Println(acc)
}
""",
        "c": """\
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
int main(int argc, char **argv) {
    (void)argv;
    uint64_t n = 100000000ULL + ((uint64_t)argc >> 20);
    uint64_t acc = 0x123456789abcdefULL;
    for (uint64_t i = 0; i < n; i++) acc += (i + acc) / 10 + (acc % 7) + (i / 1000003);
    printf("%" PRIu64 "\\n", acc);
    return 0;
}
""",
    },
    "iface_disp": {
        "desc": "200M alternating interface calls, devirtualization allowed",
        "qq": """\
iface Step: apply(x) uint
struct Add: k
Add.apply(x): x+k
struct Xor: k
Xor.apply(x): x^k
main() uses io:
 n=200000000+(args_len()>>20)
 a=Add{k=3}
 b=Xor{k=0x9e3779b9}
 s Step[2]=[&a,&b]
 acc=1
 for i..n: acc=s[i&1].apply(acc)
 print_u(acc)
""",
        "rs": """\
trait Step { fn apply(&self, x: u64) -> u64; }
struct Add(u64);
impl Step for Add { fn apply(&self, x: u64) -> u64 { x.wrapping_add(self.0) } }
struct Xor(u64);
impl Step for Xor { fn apply(&self, x: u64) -> u64 { x ^ self.0 } }
fn main() {
    let n = 200_000_000u64 + ((std::env::args().len() as u64) >> 20);
    let (a, b) = (Add(3), Xor(0x9e3779b9));
    let s: [&dyn Step; 2] = [&a, &b];
    let mut acc = 1u64;
    for i in 0..n { acc = s[(i & 1) as usize].apply(acc); }
    println!("{acc}");
}
""",
        "go": """\
package main
import ("fmt"; "os")
type Step interface { Apply(uint64) uint64 }
type Add struct{ k uint64 }
func (a *Add) Apply(x uint64) uint64 { return x + a.k }
type Xor struct{ k uint64 }
func (x *Xor) Apply(v uint64) uint64 { return v ^ x.k }
func main() {
    n := uint64(200000000) + (uint64(len(os.Args)) >> 20)
    s := [2]Step{&Add{3}, &Xor{0x9e3779b9}}
    acc := uint64(1)
    for i := uint64(0); i < n; i++ {
        acc = s[i&1].Apply(acc)
    }
    fmt.Println(acc)
}
""",
        "c": """\
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
typedef struct { uint64_t (*apply)(const void *, uint64_t); } Vtbl;
typedef struct { const void *d; const Vtbl *v; } Step;
static uint64_t add_f(const void *d, uint64_t x) { return x + *(const uint64_t *)d; }
static uint64_t xor_f(const void *d, uint64_t x) { return x ^ *(const uint64_t *)d; }
static const Vtbl va = {add_f}, vx = {xor_f};
int main(int argc, char **argv) {
    (void)argv;
    uint64_t n = 200000000ULL + ((uint64_t)argc >> 20);
    uint64_t k0 = 3, k1 = 0x9e3779b9ULL;
    const Step steps[2] = {{&k0, &va}, {&k1, &vx}};
    uint64_t acc = 1;
    for (uint64_t i = 0; i < n; i++) {
        Step s = steps[i & 1];
        acc = s.v->apply(s.d, acc);
    }
    printf("%" PRIu64 "\\n", acc);
    return 0;
}
""",
    },
    "go_mix_work": {
        "go": """\
package main
import ("fmt"; "os")
func main() {
    n := uint64(100000000) + (uint64(len(os.Args)) >> 20)
    acc := uint64(0xcbf29ce484222325)
    for i := uint64(0); i < n; i++ {
        acc ^= i * 0x9e3779b97f4a7c15
        acc *= 0x100000001b3
        acc ^= acc >> 33
    }
    fmt.Println(acc)
}
""",
    },
    "go_fib_rec": {
        "go": """\
package main
import ("fmt"; "os")
func fib(n uint64) uint64 { if n < 2 { return n }; return fib(n-1) + fib(n-2) }
func main() { fmt.Println(fib(38 + (uint64(len(os.Args)) >> 20))) }
""",
    },
    "go_quicksort": {
        "go": """\
package main
import ("fmt"; "os"; "slices")
func main() {
    n := 2000000 + (len(os.Args) >> 20)
    a := make([]uint64, n)
    x := uint64(0x123456789abcdef)
    for i := 0; i < n; i++ { x = x*6364136223846793005 + 1442695040888963407; a[i] = x }
    slices.Sort(a)
    sum := a[0]
    for i := 1; i < n; i++ {
        if a[i] <= a[i-1] { panic("out of order") }
        sum += a[i] * uint64(i+1)
    }
    fmt.Println(sum)
}
""",
    },
    "go_matmul": {
        "go": """\
package main
import ("fmt"; "os")
func main() {
    n := 256 + (len(os.Args) >> 20)
    nn := n * n
    a, b, c := make([]float64, nn), make([]float64, nn), make([]float64, nn)
    for i := 0; i < n; i++ {
        for j := 0; j < n; j++ {
            a[i*n+j] = float64((i*17+j*31)&255) * 0.00390625
            b[i*n+j] = float64((i*13+j*7+5)&255) * 0.00390625
        }
    }
    for i := 0; i < n; i++ {
        row := i * n
        for k := 0; k < n; k++ {
            aik := a[row+k]; brow := k * n
            for j := 0; j < n; j++ { c[row+j] += aik * b[brow+j] }
        }
    }
    s := 0.0
    for i, v := range c { s += v * float64(i%251+1) }
    fmt.Println(uint64(s * 65536.0))
}
""",
    },
}
