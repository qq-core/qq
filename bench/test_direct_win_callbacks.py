#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Win64 scalar callbacks with a MinGW DLL on Windows or under Wine."""

import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, matches_target, require_output, source_facts, unique_fields, wine_drive
from emu_smoke import _pe_imports
from ffi_bool_callbacks import hosted_cases
from test_direct_elf_fp_callbacks import ERASED, FLOAT_PROVIDER, TYPED
from verify_receipts import check_receipt_schema

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
DLL = "qq_callbacks.dll"
BOOL_CASES, BOOL_PROVIDER = hosted_cases(TARGET)

# Pass whole words so C does not convert the low byte to zero or one.
PROVIDER = FLOAT_PROVIDER + BOOL_PROVIDER + r'''
__asm__(".text\n.globl qq_stack_bool\nqq_stack_bool:\n"
        "mov %rcx,%rax\nsub $40,%rsp\nmov %rdx,32(%rsp)\n"
        "mov $1,%ecx\nxor $255,%rdx\nmov $3,%r8d\nmov $4,%r9d\n"
        "call *%rax\nadd $40,%rsp\nret\n");

__asm__(".text\n.globl qq_bool_word\nqq_bool_word:\nmov %rdx,%rax\nret\n"
        ".globl qq_bool_get\nqq_bool_get:\nlea qq_bool_word(%rip),%rax\nret\n");

typedef void (*write_cb)(double *, int, float, double, double);

double qq_write(write_cb f) {
    double out = 0;
    f(&out, -7, 1.25f, 4294967296.5, -0.25);
    return out;
}

int32_t qq_walk(int32_t a, int32_t b, int32_t c, int32_t d, int32_t (*visit)(void)) {
    return visit() + a + b + c + d;
}
'''

# Take both addresses so register allocation cannot hide an unnormalized argument.
STACK_BOOL = """extern qq_stack_bool(cb *byte,bits uint) uint uses mem
extern qq_bool_word(x f32,bits uint) bool
extern qq_bool_get() fn(f32,uint) bool

score(a int,b bool,c,d int,e bool) uint uses mem:
 if a+c+d!=8: return 0xffff
 p=&b
 q=&e
 (*p as uint)|((*q as uint)<<8)

main() int uses mem:
 call=qq_bool_get()
 failure int=0
 for low..256:
  bits=low|0x8000000000000000
  expected=(low!=0) as uint
  if (qq_bool_word(2.5,bits) as uint)!=expected: failure|=1
  if (call(2.5,bits) as uint)!=expected: failure|=2
  pair=qq_stack_bool(score as *byte,bits)
  if (pair&255)!=((low!=255) as uint): failure|=4
  if (pair>>8)!=expected: failure|=8
 failure
"""

WRITE = """extern qq_write(cb fn(*f64,i32,f32,f64,f64)) f64 uses mem

put(out *f64,n i32,x f32,y,z f64):
 if n==-7: *out=x as f64+y+z

main() int uses mem: if qq_write(put)==4294967297.5: 0 else: 79
"""

# The fifth argument grows the caller's stack. Keep the DLL frame live across
# the callback, then walk through the caller to the next application frame.
WALK = r"""extern qq_walk(a,b,c,d i32,visit fn() i32) i32 uses mem
extern GetModuleHandleA(name const *byte) uint uses mem
extern RtlCaptureStackBackTrace(skip,limit word,frames *uint,hash uint) half uses mem
extern RtlLookupFunctionEntry(pc uint,base *uint,history uint) uint uses mem

visit() i32 uses mem:
 app=GetModuleHandleA(0 as *byte)
 dll=GetModuleHandleA("qq_callbacks.dll\0".ptr)
 if app==0||dll==0: return 81
 frames uint[8]
 n=RtlCaptureStackBackTrace(0,frames.len as word,frames.ptr,0) as uint
 owners uint[4]=[app,dll,app,app]
 matched uint=0
 previous uint=0
 for i..n:
  base uint=0
  entry=RtlLookupFunctionEntry(frames[i],&base,0)
  if matched==0&&base!=app: continue
  if entry==0||entry==previous||base!=owners[matched]: return 82
  previous=entry
  matched++
  if matched==owners.len: return 0
 83

main() int uses mem: (qq_walk(1,2,4,8,visit) as int)-15
"""

LOCAL = """extern unused() int

total(a int,b f32,c int,d,e f64) f64: if a==1&&c==3: b as f64+d+e else: 0.0

call(cb fn(int,f32,int,f64,f64) f64) f64: cb(1,2.5,3,4294967296.5,-0.25)

main() int uses mem: if call(total)==4294967298.75: 0 else: 80
"""

NESTED = """struct Pair: x,y int
struct Holder: cb fn(Pair) int
extern by_holder(h *Holder) int uses mem

first(s Pair) int: s.x

main() int uses mem:
 h=Holder{cb=first}
 by_holder(&h)
"""

CASES = [(name, src) for name, src, _, _ in BOOL_CASES] + [
    ("typed", TYPED), ("erased", ERASED), ("stack_bool", STACK_BOOL), ("write", WRITE), ("local", LOCAL),
    ("walk", WALK),
]


def expected_imports(name):
    if name == "typed":
        return ["qq_float_foreign", "qq_float_identity", "qq_float_remember", "qq_float_same", "qq_float_wide"]
    if name == "erased":
        return ["qq_float_erased"]
    if name == "stack_bool":
        return ["qq_bool_get", "qq_bool_word", "qq_stack_bool"]
    return [] if name == "local" else [f"qq_{name}"]


def provider(cc, work):
    (work / "callbacks.c").write_text(PROVIDER, encoding="ascii")
    subprocess.run([cc, "-std=c11", "-shared", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-Wl,--export-all-symbols", "-o", DLL, "callbacks.c"], cwd=work, check=True, timeout=45)


def check(qq, work, runner):
    (work / "empty").mkdir()
    settings = dict(os.environ, PATH=str(work / "empty"), QQ_STD=str(ROOT / "std"), QQ_HOME=str(work / "home"),
                    TMPDIR=str(work), QQ_NO_CACHE="1")
    flags = ["-L", str(work)] if runner is not None else []
    for name, text in CASES:
        src = work / f"{name}.qq"
        src.write_text(text, encoding="ascii")
        for profile, mode in (("dev", []), ("release", ["--release"])):
            key = f"{name}-{profile}"
            build = [qq, "build", "-t", TARGET, *mode, src, *flags, "-lqq_callbacks", "--receipt", "-"]
            image, plain = work / f"{key}.exe", work / f"{key}-plain.exe"
            facts = None
            for output, verify in ((image, ["--verify-output"]), (plain, [])):
                raw = subprocess.check_output([*build, *verify, "-o", output], cwd=work, env=settings, timeout=30)
                proof = json.loads(raw, object_pairs_hook=unique_fields)
                check_receipt_schema(proof, output, TARGET, bool(verify))
                if proof["release"] is not bool(mode):
                    raise ValueError(f"{key} wrong receipt profile")
                facts = source_facts(proof, facts, src, TARGET)
            data = image.read_bytes()
            if not matches_target(data, TARGET):
                raise ValueError(f"{key} expected a Windows x64 image")
            if data != plain.read_bytes():
                raise ValueError(f"{key} verification changed the PE image")
            imports = _pe_imports(image).get(DLL, [])
            if sorted(imports) != expected_imports(name):
                raise ValueError(f"{key} unexpected callback imports {imports!r}")
            if runner is not None:
                result = subprocess.run([*runner, image], cwd=work, capture_output=True, timeout=45)
                require_output(key, result.returncode, result.stdout, result.stderr)
            print(f"{'PASS' if runner is not None else 'BUILD ONLY'} Win64 {key}")

    # Walking pointers and record fields must still reject callbacks that take aggregates.
    src, image = work / "nested.qq", work / "nested.exe"
    src.write_text(NESTED, encoding="ascii")
    result = subprocess.run([qq, "build", "-t", TARGET, src, "-lqq_callbacks", "--verify-output", "-o", image],
                            cwd=work, env=settings, capture_output=True, timeout=30)
    if (result.returncode != 1 or image.exists() or result.stdout
            or b"unsupported Windows x64 extern parameter type" not in result.stderr):
        raise ValueError(f"unexpected aggregate callback result {result!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-build-only", action="store_true")
    args = parser.parse_args()
    runner = (args.wine.resolve(),) if args.wine else direct_runner(TARGET, ROOT)
    cc = shutil.which("x86_64-w64-mingw32-gcc") or (shutil.which("gcc") if runner == () else None)
    if runner is None or not cc:
        if not args.allow_build_only or args.wine:
            parser.error("Win64 execution requires MinGW and either Windows x64 or --wine")
        runner = None
    with tempfile.TemporaryDirectory(prefix="qq-win-callbacks-") as tmp:
        work = Path(tmp).resolve()
        if runner is not None:
            provider(cc, work)
        errors = []
        with wine_drive(runner[0], errors.append) if runner else nullcontext():
            check(args.qq.resolve(), work, runner)
        if errors:
            raise ValueError(errors)
