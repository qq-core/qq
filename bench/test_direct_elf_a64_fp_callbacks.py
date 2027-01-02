#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise scalar floating-point callbacks across the Linux AArch64 C ABI."""

import argparse
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from ffi_bool_callbacks import hosted_cases
from test_profile_elf import check_index
from test_x64_output_symbols import CALLBACK, FDE, TEXT, dwarf

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
LIB = "libqq_a64_callbacks.so"
SIGNATURE = "i8,f32,f64,u16,f64,uint,f64,i32,f32,int,f64,u8,f32,int,f64,f64,i16,f32,u32,f64,i32"
CALL_ARGS = "-11,1.5,2.5,33,3.5,55,4.5,-77,5.5,99,6.5,111,7.5,-121,8.5,9.5,-151,10.5,171"
BOOL_CASES, BOOL_PROVIDER = hosted_cases(TARGET)
PROVIDER = r'''
#include <stdint.h>

typedef float (*narrow_cb)(float, int8_t);
typedef double (*wide_cb)(int8_t, float, double, uint16_t, double, uint64_t,
                          double, int32_t, float, int64_t, double, uint8_t,
                          float, int64_t, double, double, int16_t, float,
                          uint32_t, double, int32_t);

float qq_narrow(narrow_cb cb) { return cb(2.5f, -13); }
float qq_erased(void *cb) { return ((narrow_cb)cb)(2.5f, -13); }
static float foreign(float x, int8_t y) { return 2 * x - y; }
narrow_cb qq_foreign(void) { return foreign; }
static narrow_cb seen;
void qq_remember(narrow_cb cb) { seen = cb; }
int32_t qq_same(narrow_cb cb) { return cb == seen; }
wide_cb qq_identity(wide_cb cb) { return cb; }

double qq_wide(wide_cb cb) {
    return cb(-11, 1.5f, 2.5, 33, 3.5, 55, 4.5, -77, 5.5, 99, 6.5,
              111, 7.5f, -121, 8.5, 9.5, -151, 10.5f, 171, 11.5, -181);
}
''' + BOOL_PROVIDER
PROBE = r'''
wide(a i8,b f32,c f64,d u16,e f64,f uint,g f64,h i32,i f32,j int,k f64,l u8,
 m f32,n int,o,p f64,q i16,r f32,s u32,t f64,u i32) f64:
 if a!=-11||b!=1.5||c!=2.5||d!=33||e!=3.5||f!=55: return 51.0
 if g!=4.5||h!=-77||i!=5.5||j!=99||k!=6.5||l!=111: return 52.0
 if m!=7.5||n!=-121||o!=8.5||p!=9.5||q!=-151||r!=10.5||s!=171||u!=-181: return 53.0
 {check}
 97.25
'''
INVOKE = f'''
invoke(cb fn({SIGNATURE}) f64,t f64) f64:
 cb({CALL_ARGS},t,-181)
'''
IDENTITY = f"extern qq_identity(cb fn({SIGNATURE}) f64) fn({SIGNATURE}) f64 uses mem\n"
TYPED = IDENTITY + f'''
extern qq_wide(cb fn({SIGNATURE}) f64) f64 uses mem
extern qq_narrow(cb fn(f32,i8) f32) f32 uses mem
extern qq_remember(cb fn(f32,i8) f32) uses mem
extern qq_same(cb fn(f32,i8) f32) i32 uses mem
extern qq_foreign() fn(f32,i8) f32 uses mem
''' + PROBE.format(check="if t!=11.5: return 54.0") + INVOKE + r'''
small(x f32,y i8) f32: x+(y as f32)
twin(x f32,y i8) f32: x+(y as f32)

main() int uses mem:
 saved=small
 if qq_narrow(saved)!=-10.5: return 61
 qq_remember(small)
 if qq_same(saved)!=1||qq_same(twin)!=0: return 62
 if qq_wide(wide)!=97.25: return 63
 roundtrip=qq_identity(wide)
 if (roundtrip as *byte)!=(wide as *byte)||invoke(roundtrip,11.5)!=97.25: return 64
 foreign=qq_foreign()
 if foreign(4.5,-6)!=15.0: return 65
 0
'''
ERASED = r'''
extern qq_erased(cb *byte) f32 uses mem
small(x f32,y i8) f32: x+(y as f32)

main() int uses mem:
 if qq_erased(small as *byte)!=-10.5: return 61
 0
'''
TRACE = PROBE.format(check="assert(t>0.0)") + INVOKE + r'''
main() int uses io mem:
 {setup}
 t=if args_len()==1: -11.5 else: 11.5
 if invoke(cb,t)!=97.25: return 61
 0
'''


def run(command, settings=None, status=0):
    result = subprocess.run(command, env=settings, capture_output=True, timeout=45)
    if result.returncode != status:
        raise ValueError((command, result.returncode, result.stdout, result.stderr))
    return result


def check_adapters(image, count, tail):
    sections = run(["readelf", "-SW", image]).stdout.decode()
    table = run(["readelf", "--debug-dump=frames-interp", image]).stdout.decode()
    check_index(image, sections, table)
    _, address, offset, _ = TEXT.search(sections).groups()
    base = int(address, 16)
    code = image.read_bytes()[int(offset, 16):]
    records = list(FDE.finditer(table))
    ranges = {}
    for line in run(["readelf", "-Ws", image]).stdout.decode().splitlines():
        fields = line.split()
        if len(fields) != 8 or fields[3] != "FUNC" or not fields[7].startswith(CALLBACK):
            continue
        start, size, name = int(fields[1], 16), int(fields[2]), fields[7]
        end = start + size
        if name != f"{CALLBACK}{start - base}" or name in ranges or size < 8 or size % 4:
            raise ValueError(line)
        ranges[name] = start, end
        entry, = (r for r in records if (int(r[2], 16), int(r[3], 16)) == (start, end))
        block = table[entry.end() - 1:].split("\n\n", 1)[0].splitlines()[1:]
        last, = struct.unpack_from("<I", code, end - base - 4)
        if tail:
            if last >> 26 != 5 or any(row.strip() for row in block):
                raise ValueError((line, block))
            continue
        # A wide callback moves sp again to pass stack arguments. The CFA stays on x29.
        first, link = struct.unpack_from("<II", code, start - base)
        if (first, link, last) != (0xA9BF7BFD, 0x910003FD, 0xD65F03C0):
            raise ValueError(line)
        rows = [(int(r[0], 16), *r[1:]) for text in block[1:] if (r := text.split())]
        if rows != [(start, "sp+0", "u", "s"), (start + 4, "sp+16", "c-16", "c-8"),
                    (start + 8, "x29+16", "c-16", "c-8"), (end - 4, "sp+0", "u", "s")]:
            raise ValueError((line, rows))
    if len(ranges) != count:
        raise ValueError((image, ranges, count))
    dwarf(image, ranges)


def exercise(qq, work, cc, runner):
    provider = work / "provider.c"
    provider.write_text(PROVIDER, encoding="utf-8")
    run([cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-nostdlib", "-shared", "-fPIC",
         f"-Wl,-soname,{LIB}", "-o", work / LIB, provider])
    empty = work / "empty"
    empty.mkdir()
    build = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1",
             "QQ_HOME": str(work / "home"), "TMPDIR": str(work), "LC_ALL": "C"}
    runtime = {"LD_LIBRARY_PATH": str(work), "LC_ALL": "C"}
    unlinked = TRACE.format(setup="cb=wide")
    cases = (("erased", ERASED, True, False), ("typed", TYPED, True, False),
             ("static_trace", unlinked, False, True), ("unused_trace", IDENTITY + unlinked, False, True),
             ("hosted_trace", IDENTITY + TRACE.format(setup="cb=qq_identity(wide)"), True, True))
    for name, body, linked, debug in (*cases, *BOOL_CASES):
        path = work / f"{name}.qq"
        path.write_text(body, encoding="utf-8")
        modes = (("-g",), ("--release", "-g")) if debug else ((), ("-g",), ("--release",))
        if name in ("typed", "bool_erased"):
            modes += (("--profile",),)
        libs = ("-l", LIB) if linked else ()
        for flags in modes:
            image = work / name
            receipt = work / f"{name}.json"
            run([qq, "build", "-t", TARGET, "--verify-output", "--receipt", receipt, *flags, *libs,
                 "-o", image, path], build)
            verified_artifact(receipt.read_bytes(), image, TARGET, "--release" in flags or "--profile" in flags)
            if name in ("typed", "bool_erased") and ("-g" in flags or "--profile" in flags):
                check_adapters(image, 3 if name == "typed" else 1, name == "bool_erased")
            run([*runner, image, *(["valid"] if debug else [])], runtime)
            if debug:
                trace = run([*runner, image], runtime, status=1).stderr
                lines = trace.decode().splitlines()
                expected = ["qq trap 0x01 (assert)"]
                for fn, marker in (("wide", "assert(t>"), ("invoke", "cb(-11"), ("main", "invoke(cb,t)")):
                    line = body[:body.index(marker)].count("\n") + 1
                    expected.append(f"  in {fn} ({path.name}:{line})")
                if lines != expected:
                    raise ValueError((lines, expected))
            print(f"PASS {TARGET} {name} {' '.join(flags) or 'checked'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--aarch64-sysroot", type=Path, default=Path("/usr/aarch64-linux-gnu"))
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        print(f"SKIP {TARGET} requires native AArch64 Linux or qemu-aarch64")
        return
    sysroot = args.aarch64_sysroot.resolve() if runner else Path("/")
    if not (sysroot / "lib/ld-linux-aarch64.so.1").is_file():
        print(f"SKIP {TARGET} glibc loader is missing under {sysroot}")
        return
    cc = shutil.which("aarch64-linux-gnu-gcc" if runner else "cc")
    if cc is None:
        print(f"SKIP {TARGET} requires a C compiler for the fixture library")
        return
    if runner:
        runner = (*runner, "-L", str(sysroot))
    with tempfile.TemporaryDirectory(prefix="qq-elf-a64-fp-callbacks-") as directory:
        exercise(args.qq.resolve(), Path(directory).resolve(), cc, runner)


if __name__ == "__main__":
    main()
