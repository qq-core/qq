"""Go counterparts to the core runtime benchmarks in suite.py."""

PROGRAM = """\
package main
import ("fmt"; "os")
"""

# Go has no numeric conversion for booleans. Add a byte per match in all four languages.
COUNTING = PROGRAM + """\
func bit(ok bool) byte {
    if ok { return 1 }
    return 0
}
"""

GO_KERNELS = {
    "mix_work": {
        "desc": "100 million rounds of integer mixing",
        "go": PROGRAM + """\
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
    "fib_rec": {
        "desc": "Recursive Fibonacci at 38",
        "go": PROGRAM + """\
func fib(n uint64) uint64 { if n < 2 { return n }; return fib(n-1) + fib(n-2) }
func main() { fmt.Println(fib(38 + (uint64(len(os.Args)) >> 20))) }
""",
    },
    "sieve": {
        "desc": "Count primes through ten million with a byte sieve",
        "go": COUNTING + """\
func main() {
    n := 10_000_000 + (len(os.Args) >> 20)
    comp := make([]byte, n+1)
    for i := 2; i*i <= n; i++ {
        if comp[i] != 0 { continue }
        step := i * 2
        if i == 2 { step = i }
        for j := i*i; j <= n; j += step { comp[j] = 1 }
    }
    var count uint64
    for start := 2; start <= n; start += 128 {
        var total byte
        for _, c := range comp[start:min(start+128, len(comp))] {
            total += bit(c == 0)
        }
        count += uint64(total)
    }
    fmt.Println(count)
}
""",
    },
    "quicksort": {
        "desc": "Two million integers, Hoare quicksort in qq and C, Rust sort_unstable and Go slices.Sort",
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
    "matmul": {
        "desc": "256 by 256 matrices of double-precision numbers",
        "go": PROGRAM + """\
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
        out := c[row:row+n]
        for k := 0; k < n; k++ {
            aik := a[row+k]
            brow := k * n
            right := b[brow:brow+n]
            for j := range out { out[j] += aik * right[j] }
        }
    }
    s := 0.0
    for i, v := range c { s += v * float64(i%251+1) }
    fmt.Println(uint64(s * 65536.0))
}
""",
    },
    "hashmap": {
        "desc": "500,000 inserts and 500,000 lookups, qq map.u64_new, linear probing in C, Rust HashMap and Go map",
        "go": PROGRAM + """\
func main() {
    n := uint64(500_000 + (len(os.Args) >> 20))
    m := make(map[uint64]uint64)
    for i := range n {
        m[i*0x9e3779b97f4a7c15+1] = i ^ 0x5a5a5a5a
    }
    var sum uint64
    for i := range n {
        sum += m[(i+125_000)*0x9e3779b97f4a7c15+1]
    }
    fmt.Println(sum)
}
""",
    },
    "byte_scan": {
        "desc": "Generate 16 MiB of ASCII and count digits, spaces and lowercase letters",
        "go": COUNTING + """\
func main() {
    n := 16_777_216 + (len(os.Args) >> 20)
    buf := make([]byte, n)
    x := uint64(0x9e3779b97f4a7c15)
    for i := range buf {
        x = x*6364136223846793005 + 1442695040888963407
        buf[i] = byte(x >> 56) & 127
    }
    var d, sp, lo uint64
    for start := 0; start < n; start += 128 {
        var digits, spaces, lower byte
        for _, c := range buf[start:min(start+128, n)] {
            digits += bit(c-'0' < 10)
            spaces += bit(c == ' ')
            lower += bit(c-'a' < 26)
        }
        d += uint64(digits)
        sp += uint64(spaces)
        lo += uint64(lower)
    }
    fmt.Println(d | (sp << 22) | (lo << 40))
}
""",
    },
}
