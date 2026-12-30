#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise scalar floating-point callbacks across the Linux x86-64 C ABI."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from ffi_bool_callbacks import hosted_cases

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
LIB = "libqq_float_callbacks.so"

BOOL_CASES, BOOL_PROVIDER = hosted_cases(TARGET)
FLOAT_PROVIDER = r'''
#include <stdint.h>

typedef double (*wide_cb)(int8_t, float, double, uint16_t, double, uint64_t,
                         double, int32_t, float, int64_t, double, uint8_t,
                         float, int64_t, double, double, int16_t, float);
typedef float (*narrow_cb)(float, int8_t);

double qq_float_wide(wide_cb cb) {
    return cb(-11, 1.5f, 2.5, 33, 3.5, 55, 4.5, -77, 5.5f, 99,
              6.5, 111, 7.5f, -121, 8.5, 9.5, -151, 10.5f);
}

float qq_float_erased(void *cb) {
    return ((narrow_cb)cb)(2.5f, -13);
}

static uint32_t identity_calls;

narrow_cb qq_float_identity(narrow_cb cb) {
    ++identity_calls;
    return cb;
}

uint32_t qq_float_identity_calls(void) {
    return identity_calls;
}

static float foreign(float x, int8_t y) {
    return 2 * x - y;
}

narrow_cb qq_float_foreign(void) {
    return foreign;
}

static wide_cb remembered;

void qq_float_remember(wide_cb cb) {
    remembered = cb;
}

int32_t qq_float_same(wide_cb cb) {
    return cb == remembered;
}
'''

TYPED = r'''
extern qq_float_wide(cb fn(i8,f32,f64,u16,f64,uint,f64,i32,f32,int,f64,u8,f32,int,f64,f64,i16,f32) f64) f64 uses mem
extern qq_float_remember(cb fn(i8,f32,f64,u16,f64,uint,f64,i32,f32,int,f64,u8,f32,int,f64,f64,i16,f32) f64) uses mem
extern qq_float_same(cb fn(i8,f32,f64,u16,f64,uint,f64,i32,f32,int,f64,u8,f32,int,f64,f64,i16,f32) f64) i32 uses mem
extern qq_float_identity(cb fn(f32,i8) f32) fn(f32,i8) f32 uses mem
extern qq_float_foreign() fn(f32,i8) f32 uses mem

probe(a i8,b f32,c f64,d u16,e f64,f uint,g f64,h i32,i f32,j int,k f64,l u8,m f32,n int,o,p f64,q i16,r f32) f64:
 if a!=-11||b!=1.5||c!=2.5||d!=33||e!=3.5||f!=55: return 51.0
 if g!=4.5||h!=-77||i!=5.5||j!=99||k!=6.5||l!=111: return 52.0
 if m!=7.5||n!=-121||o!=8.5||p!=9.5||q!=-151||r!=10.5: return 53.0
 97.25

small(x f32,y i8) f32: x+(y as f32)
twin(x f32,y i8) f32: x+(y as f32)

main() int uses mem:
 saved=probe
 if qq_float_wide(saved)!=97.25: return 51
 qq_float_remember(probe)
 if qq_float_same(saved)!=1: return 52
 roundtrip=qq_float_identity(small)
 if roundtrip(4.5,-6)!=-1.5: return 53
 foreign=qq_float_foreign()
 if foreign(4.5,-6)!=15.0: return 54
 if (roundtrip as *byte)==(twin as *byte): return 55
 0
'''

ERASED = r'''
extern qq_float_erased(cb *byte) f32 uses mem

small(x f32,y i8) f32: x+(y as f32)

main() int uses mem:
 if qq_float_erased(small as *byte)!=-10.5: return 51
 0
'''

TRACE = r'''
divide(x f32,y i8) f32:
 q=12/(y as int)
 x+(q as f32)

bridge(cb fn(f32,i8) f32,y i8) f32: cb(3.5,y)

main() int uses io mem:
 {setup}
 y=(args_len() as i8)-1
 if bridge(cb,y)!=15.5: return 51
 0
'''

HOSTED_PROFILE = r'''
extern qq_float_identity(cb fn(f32,i8) f32) fn(f32,i8) f32 uses mem

small(x f32,y i8) f32: x+(y as f32)

main() int uses alloc mem:
 cb=qq_float_identity(small)
 if cb(4.5,-6)!=-1.5: return 51
 trust:
  p=alloc(32)
  p[0]=9
  q=realloc(p,96)
  value=q[0]
  free(q)
  if value!=9: return 52
 0
'''


def run(command, settings, status=0):
    result = subprocess.run(command, env=settings, capture_output=True, timeout=45)
    if result.returncode != status:
        raise ValueError((command, result.returncode, result.stdout, result.stderr))
    return result


def check_profile_ranges(qq, work, build, runtime):
    src, image, receipt = (work / f"hosted_profile{suffix}" for suffix in (".qq", "", ".json"))
    src.write_text(HOSTED_PROFILE, encoding="utf-8")
    run([qq, "build", "-t", TARGET, "--profile", "--verify-output", "--receipt", receipt,
         "-l", LIB, "-o", image, src], build)
    verified_artifact(receipt.read_bytes(), image, TARGET, True)
    expected = {b"__qq_rt_" + name for name in (b"heap_lock", b"alloc", b"free", b"realloc")}
    names, callbacks, ranges = set(), set(), []
    for line in run(["readelf", "--wide", "--symbols", image], None).stdout.splitlines():
        fields = line.split()
        if len(fields) != 8 or fields[3] != b"FUNC":
            continue
        _, value, size, _, _, _, _, name = fields
        if name.startswith(b"__qq_callback$"):
            callbacks.add(name)
        elif name not in expected:
            continue
        if name in names or int(size) <= 0:
            raise ValueError(f"Invalid profiled function range: {line!r}")
        names.add(name)
        start = int(value, 16)
        ranges.append((start, start + int(size)))
    if len(callbacks) != 1 or names - callbacks != expected:
        raise ValueError(f"Missing profiled function symbols: {names!r}")
    ordered = sorted(ranges)
    if any(hi > next_lo for (_, hi), (next_lo, _) in zip(ordered, ordered[1:])):
        raise ValueError(f"Overlapping profiled function ranges: {ordered!r}")
    run([image], runtime)
    print(f"PASS {TARGET} hosted profile callback and allocator ranges")


def exercise(qq, work, cc):
    provider = work / "provider.c"
    provider.write_text(FLOAT_PROVIDER + BOOL_PROVIDER, encoding="utf-8")
    run([cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
         f"-Wl,-soname,{LIB}", "-o", work / LIB, provider], None)
    empty = work / "empty"
    empty.mkdir()
    build = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1",
             "QQ_HOME": str(work / "home"), "TMPDIR": str(work), "LC_ALL": "C"}
    runtime = {"LD_LIBRARY_PATH": str(work), "LC_ALL": "C"}
    check_profile_ranges(qq, work, build, runtime)
    identity = "extern qq_float_identity(cb fn(f32,i8) f32) fn(f32,i8) f32 uses mem\n"
    static_trace = TRACE.format(setup="cb=divide")
    unused_trace = identity + static_trace
    count = "extern qq_float_identity_calls() u32 uses mem\n"
    hosted_trace = identity + count + TRACE.format(
        setup="cb=qq_float_identity(divide)\n if qq_float_identity_calls()!=1: return 56")
    cases = (("typed", TYPED, True, False), ("erased", ERASED, True, False),
             ("static_trace", static_trace, False, True), ("unused_trace", unused_trace, False, True),
             ("hosted_trace", hosted_trace, True, True))
    for name, body, linked, debug in (*cases, *BOOL_CASES):
        path = work / f"{name}.qq"
        path.write_text(body, encoding="utf-8")
        modes = (("-g",), ("--release", "-g")) if debug else ((), ("--release",))
        if name == "typed":
            modes += (("--release", "--mir"),)
        libs = ("-l", LIB) if linked else ()
        for flags in modes:
            image = work / name
            receipt = work / f"{name}.json"
            run([qq, "build", "-t", TARGET, "--verify-output", "--receipt", receipt, *flags,
                 *libs, "-o", image, path], build)
            verified_artifact(receipt.read_bytes(), image, TARGET, "--release" in flags)
            if debug:
                run([image, "valid"], runtime)
                trace = run([image], runtime, status=1).stderr
                frames = [line.split()[:2] for line in trace.splitlines()[1:]]
                if b"div0" not in trace or frames != [[b"in", symbol] for symbol in (b"divide", b"bridge", b"main")]:
                    raise ValueError(trace)
            else:
                run([image], runtime)
            print(f"PASS {TARGET} {name} {' '.join(flags) or 'checked'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if direct_runner(TARGET, ROOT) != ():
        print(f"SKIP {TARGET} requires native x86-64 Linux")
        return
    cc = shutil.which("cc")
    if cc is None:
        print(f"SKIP {TARGET} requires a C compiler for the fixture library")
        return
    with tempfile.TemporaryDirectory(prefix="qq-elf-fp-callbacks-") as directory:
        exercise(args.qq.resolve(), Path(directory).resolve(), cc)


if __name__ == "__main__":
    main()
