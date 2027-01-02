#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pass records both ways through Linux C function pointers."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import build_verified, direct_runner, require_output

CI_SUITE = "sh"
ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux")
LIB = "libqq_record_callbacks.so"

PROVIDER = r'''
#include <stdint.h>

typedef uint64_t U;
typedef struct { U a, b; } Pair;
typedef struct { double x; U n; } Mixed;
typedef struct { U a, b, c; } Words;
typedef struct { double x, y, z; } Triple;

Mixed qq_mix(Mixed p) { return (Mixed){p.x + 2, p.n + 3}; }
Words qq_words(Words p) { return (Words){p.b, p.c, p.a}; }
Triple qq_triple(Triple p) { return (Triple){p.z, p.x, p.y}; }

// The record spills on both targets. The trailing double still uses FP register zero.
Mixed qq_spill(U a, U b, U c, U d, U e, U f, U g, Mixed p, double tail) {
    return (Mixed){p.x + 2*tail, p.n + a + 2*b + 3*c + 4*d + 5*e + 6*f + 7*g};
}

// SysV leaves R9 free for the final scalar when the pair does not fit.
U qq_last(U a, U b, U c, U d, U e, Pair p, U last) {
    return a + b + c + d + e + 2*p.a + 3*p.b + 5*last;
}

uint8_t *qq_echo(uint8_t *p) { return p; }

typedef struct { uint8_t a, b, c; } Tiny;
typedef Tiny (*Rotate)(Tiny);
static Tiny combined(Tiny t) { return (Tiny){t.c, t.a + 1, t.b + 2}; }
Rotate qq_select(Rotate cb) {
    Tiny out = cb((Tiny){2, 3, 5});
    return out.a == 3 && out.b == 5 && out.c == 2 ? combined : cb;
}

int32_t qq_visit(uint8_t *mix, uint8_t *words, uint8_t *triple, uint8_t *spill, uint8_t *last) {
    Mixed m = ((Mixed (*)(Mixed))mix)((Mixed){3.5, 7});
    if (m.x != 7.0 || m.n != 12) return 51;
    Words w = ((Words (*)(Words))words)((Words){2, 3, 5});
    if (w.a != 5 || w.b != 2 || w.c != 3) return 52;
    Triple t = ((Triple (*)(Triple))triple)((Triple){1.25, 2.5, 4.75});
    if (t.x != 2.5 || t.y != 4.75 || t.z != 1.25) return 53;
    typedef Mixed (*Wide)(U, U, U, U, U, U, U, Mixed, double);
    Mixed v = ((Wide)spill)(1, 2, 3, 4, 5, 6, 7, (Mixed){1.5, 4}, 0.25);
    if (v.x != 2.0 || v.n != 144) return 54;
    typedef U (*Last)(U, U, U, U, U, Pair, U);
    if (((Last)last)(1, 2, 3, 4, 5, (Pair){7, 11}, 13) != 127) return 57;
    return 0;
}
'''

SOURCE = r'''
struct Pair: a,b uint
struct Mixed: x f64,n uint
struct Words: a,b,c uint
struct Triple: x,y,z f64
extern dlsym(handle *byte,name const *byte) *byte uses io mem
extern qq_echo(p *byte) *byte uses mem
extern qq_visit(m,w,t,v,l *byte) i32 uses mem

mix(p Mixed) Mixed: Mixed{p.x*2,p.n+5}
words(p Words) Words: Words{p.c,p.a,p.b}
triple(p Triple) Triple: Triple{p.y,p.z,p.x}
spill(a,b,c,d,e,f,g uint,p Mixed,tail f64) Mixed:
 Mixed{p.x+2*tail,p.n+a+2*b+3*c+4*d+5*e+6*f+7*g}

last(a,b,c,d,e uint,p Pair,n uint) uint: a+b+c+d+e+2*p.a+3*p.b+5*n

apply(cb fn(Mixed) Mixed) Mixed: cb(Mixed{1.5,4})

main() int uses io mem:
 if args_len()==2:
  saved=qq_echo(mix as *byte)
  if saved!=(mix as *byte): return 55
  status=qq_visit(saved,words as *byte,triple as *byte,spill as *byte,last as *byte)
  if status!=0: return status as int
  again=apply(saved as fn(Mixed) Mixed)
  if again.x!=3.0||again.n!=9: return 56
  return 17
 null=0 as *byte
 mp=dlsym(null,"qq_mix\0".ptr)
 wp=dlsym(null,"qq_words\0".ptr)
 tp=dlsym(null,"qq_triple\0".ptr)
 vp=dlsym(null,"qq_spill\0".ptr)
 if mp==null||wp==null||tp==null||vp==null: return 60
 m=apply(mp as fn(Mixed) Mixed)
 if m.x!=3.5||m.n!=7: return 61
 cw=wp as fn(Words) Words
 w=cw(Words{2,3,5})
 if w.a!=3||w.b!=5||w.c!=2: return 62
 ct=tp as fn(Triple) Triple
 t=ct(Triple{1.25,2.5,4.75})
 if t.x!=4.75||t.y!=1.25||t.z!=2.5: return 63
 cv=vp as fn(uint,uint,uint,uint,uint,uint,uint,Mixed,f64) Mixed
 v=cv(1,2,3,4,5,6,7,Mixed{1.5,4},0.25)
 if v.x!=2.0||v.n!=144: return 64
 lp=dlsym(null,"qq_last\0".ptr)
 if lp==null: return 65
 cl=lp as fn(uint,uint,uint,uint,uint,Pair,uint) uint
 if cl(1,2,3,4,5,Pair{7,11},13)!=127: return 66
 23
'''


# Keep the typed declaration in a separate build. Its presence must not
# supply any information to the erased-address and runtime lookup cases.
TYPED = r'''
struct Tiny: a,b,c byte
struct Box: left byte,t Tiny,right byte
extern qq_select(cb fn(Tiny) Tiny) fn(Tiny) Tiny uses mem
rotate(t Tiny) Tiny: Tiny{t.b,t.c,t.a}

main() int uses mem:
 box=Box{7,Tiny{2,3,5},11}
 cb=qq_select(rotate)
 box.t=cb(box.t)
 if box.left!=7||box.right!=11: return 71
 if box.t.a!=5||box.t.b!=3||box.t.c!=5: return 72
 0
'''


# The C pair and the hidden qq result address each force a stack spill.
# The trace must cross both argument areas and the adapter's record storage.
TRACE = r'''struct Pair: a,b uint
extern qq_echo(p *byte) *byte uses mem
wide(a,b,c,d,e,f,g uint,p Pair) Pair:
 assert(p.b==11)
 Pair{a+b+c+d+e+f+g,p.a}
invoke(cb fn(uint,uint,uint,uint,uint,uint,uint,Pair) Pair,n uint) Pair:
 cb(1,2,3,4,5,6,7,Pair{9,n})
main() int uses io mem:
 cb=qq_echo(wide as *byte) as fn(uint,uint,uint,uint,uint,uint,uint,Pair) Pair
 n=if args_len()==1: 0 else: 11
 p=invoke(cb,n)
 if p.a==28&&p.b==9: 0 else: 1
'''


def check_trace(qq, target, work, runner, build):
    source = work / "trace.qq"
    source.write_text(TRACE, encoding="utf-8")
    expected = ["qq trap 0x01 (assert)"]
    for name, marker in (("wide", "assert("), ("invoke", "cb(1,"), ("main", "invoke(cb,n)")):
        line = TRACE[:TRACE.index(marker)].count("\n") + 1
        expected.append(f"  in {name} ({source.name}:{line})")
    for flags in (("-g",), ("--release", "-g")):
        image = work / "trace"
        build_verified(qq, target, source, image, *flags, f"-l{LIB}", cwd=work, env=build)
        for args in (("valid",), ()):
            result = subprocess.run([*runner, image, *args], cwd=work, env={"LD_LIBRARY_PATH": str(work)},
                                    capture_output=True, timeout=45)
            lines = result.stderr.decode().splitlines()
            if result.returncode != int(not args) or result.stdout or lines != ([] if args else expected):
                raise ValueError((flags, result.returncode, result.stdout, lines, expected))
        print(f"PASS {target} {' '.join(flags)} record callback trace")


def exercise(qq, target, arm_sysroot, work):
    runner = direct_runner(target, ROOT)
    arm = target == "aarch64-linux"
    if runner is None or (runner and not arm):
        need = "native Linux or QEMU AArch64" if arm else "native x86-64 Linux"
        print(f"SKIP {target} requires {need}")
        return
    sysroot = arm_sysroot if runner else Path("/")
    loader = "lib/ld-linux-aarch64.so.1" if arm else "lib64/ld-linux-x86-64.so.2"
    cc = shutil.which("aarch64-linux-gnu-gcc" if runner else "cc")
    if not cc or not (sysroot / loader).is_file():
        print(f"SKIP {target} requires a C compiler and glibc loader under {sysroot}")
        return
    (work / "empty").mkdir(parents=True)
    (work / "provider.c").write_text(PROVIDER, encoding="utf-8")
    (work / "main.qq").write_text(SOURCE, encoding="utf-8")
    (work / "typed.qq").write_text(TYPED, encoding="utf-8")
    subprocess.run([cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-nostdlib", "-shared", "-fPIC",
                    f"-Wl,-soname,{LIB}", "-o", LIB, "provider.c"], cwd=work, check=True, timeout=45)
    build = {"PATH": str(work / "empty"), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1",
             "QQ_HOME": str(work / "home"), "TMPDIR": str(work), "LC_ALL": "C"}
    if runner:
        runner = (*runner, "-L", str(sysroot))
    for mode, flags in (("checked", ()), ("debug", ("-g",)), ("release", ("--release",))):
        for case, inputs in (("main", ((), ("callback",))), ("typed", ((),))):
            image = work / f"{case}-{mode}"
            build_verified(qq, target, work / f"{case}.qq", image, *flags, f"-l{LIB}", cwd=work, env=build)
            for args in inputs:
                result = subprocess.run([*runner, image, *args], cwd=work, env={"LD_LIBRARY_PATH": str(work)},
                                        capture_output=True, timeout=45)
                action = "typed" if case == "typed" else "callback" if args else "dlsym"
                name = f"{target} {mode} {action}"
                # Distinct exits prove that both argument paths ran.
                expected = 0 if case == "typed" else 17 if args else 23
                require_output(name, result.returncode, result.stdout, result.stderr, expected_status=expected)
                print(f"PASS {name} record arguments and results")
    if arm:
        check_trace(qq, target, work, runner, build)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS, action="append")
    parser.add_argument("--aarch64-sysroot", type=Path, default=Path("/usr/aarch64-linux-gnu"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-elf-record-callbacks-") as temp:
        for target in dict.fromkeys(args.target or TARGETS):
            exercise(args.qq.resolve(), target, args.aarch64_sysroot.resolve(), Path(temp).resolve() / target)


if __name__ == "__main__":
    main()
