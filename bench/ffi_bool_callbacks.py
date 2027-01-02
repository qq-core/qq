# SPDX-License-Identifier: Apache-2.0
"""Shared scalar callback cases for direct native targets."""

# Cross the integer register limit on both architectures while keeping the
# first argument in the floating-point bank. Recover the same pointer from C.
MIXED = (
    """extern probe(f fn(f32,bool,int,int,int,int,int,int,int,bool,bool) bool) fn(
 f32,bool,int,int,int,int,int,int,int,bool,bool) bool

check(x f32,on bool,a,b,c,d,e,f,g int,u,v bool) bool:
 x==2.5&&!on&&a+b+c+d+e+f+g==28&&u&&!v

main() int uses mem:
 cb=probe(check)
 if (cb as *byte)!=(check as *byte): return 71
 if !cb(2.5,false,1,2,3,4,5,6,7,true,false): return 72
 if cb(2.5,false,1,2,3,4,5,6,7,true,true): return 73
 0
""",
    """typedef long long word;
typedef _Bool (*mixed_cb)(float, _Bool, word, word, word, word, word, word, word, _Bool, _Bool);
mixed_cb probe(mixed_cb f) {
    return f(2.5f, 0, 1, 2, 3, 4, 5, 6, 7, 1, 0) ? f : 0;
}
""",
)

ERASED = (
    """extern struct ScoreCallback
extern probe(cb const *ScoreCallback) const *ScoreCallback

score(n f32,active bool) i32: if n==2.5&&active: 73 else: 2

main() int uses mem:
 raw=probe(score as const *ScoreCallback)
 if raw!=(score as const *ScoreCallback): return 69
 cb=raw as fn(f32,bool) i32
 if cb(2.5,true)!=73||cb(2.5,false)!=2: return 70
 0
""",
    """struct ScoreCallback;
typedef int (*score_cb)(float, _Bool);
const struct ScoreCallback *probe(const struct ScoreCallback *p) {
    return ((score_cb)p)(2.5f, 1) == 73 ? p : 0;
}
""",
)

# C owns only the low byte of a boolean register. Supply false with nonzero
# upper bits on the way into qq and on the way back from an indirect C call.
ARGUMENT = """extern probe(cb *byte) i32 uses mem

score(active bool) i32: if active: 2 else: 73

read_flag(p const *bool) uint: *p as uint
twice_flag(p const *bool) uint: if *p: 2 else: 0
inspect(flag bool,reader fn(const *bool) uint) uint: reader(&flag)

main() int uses mem:
 if probe(score as *byte)!=73: return 74
 // Keep the second read indirect while Clang inlines the call with a false argument.
 visit=inspect
 x=visit(true,read_flag)+23
 reader=if x==24: read_flag else: twice_flag
 visit((x & 1)==1||x>24,reader) as int
"""

RESULT = """extern probe() fn(f32) bool uses mem

main() int uses mem:
 cb=probe()
 if cb(2.5): 75 else: 0
"""


def cases(*, x64=False, darwin=False, win64=False):
    def provider(code):
        name = "_probe" if darwin else "probe"
        body = r"\n".join((".text", ".p2align 2", f".globl {name}", f"{name}:", *code, ""))
        return f'__asm__("{body}");\n'

    if x64 or win64:
        src, dst = ("%rcx", "%ecx") if win64 else ("%rdi", "%edi")
        argument = (f"mov {src},%rax", f"mov $256,{dst}", "jmp *%rax")
        result = ("lea 1f(%rip),%rax", "ret", "1:", "mov $256,%eax", "ret")
    else:
        argument = ("mov x9,x0", "mov x0,#0x100000000", "br x9")
        result = ("adr x0,1f", "ret", "1:", "mov x0,#0x100000000", "ret")
    return {"bool_mixed": MIXED, "bool_fp_erased": ERASED,
            "bool_erased": (ARGUMENT, provider(argument)),
            "bool_result": (RESULT, provider(result))}


def hosted_cases(target):
    sources, providers = [], []
    for name, (source, provider) in cases(x64=target == "x86_64-linux", win64=target == "x86_64-windows").items():
        symbol = f"qq_{name}"
        sources.append((name, source.replace("probe", symbol), True, False))
        providers.append(provider.replace("probe", symbol))
    return sources, "".join(providers)
