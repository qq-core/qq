#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise scalar C callbacks and packed stack arguments on Darwin arm64."""

import argparse
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from ffi_bool_callbacks import cases as bool_cases
from test_a64_darwin_extern_abi import emulate, read_macho

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64"
LIB = "qq_callbacks"

CASES = {
    **bool_cases(darwin=True),
    "fp_roundtrip": (
        """extern probe(cb fn(f32,i8) f64) fn(f32,i8) f64

sum(a f32,b i8) f64: (a as f64)+(b as f64)

main() int uses mem:
 cb=probe(sum)
 if (cb as *byte)!=(sum as *byte)||cb(1.75,-2)!=-0.25: return 61
 0
""",
        """typedef double (*callback)(float, signed char);
callback probe(callback f) { return f(9.5f, -3) == 6.5 ? f : 0; }
""",
    ),
    "mixed_spill": (
        """extern probe(cb fn(f64,f64,f64,f64,f64,f64,f64,f64,f32,uint,uint,uint,uint,uint,uint,
 uint,uint,i8,i8,i16,i32) f32) f32

mixed(a,b,c,d,e,f,g,h f64,s f32,k,l,m,n,o,p,q,r uint,x,y i8,z i16,w i32) f32:
 if a+b+c+d+e+f+g+h!=36.0||k+l+m+n+o+p+q+r!=188: return 81.0
 if s!=9.25||x!=-17||y!=42||z!=-1501||w!=300003: return 82.0
 42.5

main() int uses mem:
 if probe(mixed)!=42.5: return 62
 0
""",
        """typedef float (*callback)(double, double, double, double, double, double, double, double, float,
                          unsigned long long, unsigned long long, unsigned long long, unsigned long long,
                          unsigned long long, unsigned long long, unsigned long long, unsigned long long,
                          signed char, signed char, short, int);
float probe(callback f) {
    return f(1., 2., 3., 4., 5., 6., 7., 8., 9.25f, 20, 21, 22, 23, 24, 25, 26, 27, -17, 42, -1501, 300003);
}
""",
    ),
    "packed_roundtrip": (
        """extern probe(cb fn(uint,uint,uint,uint,uint,uint,
 uint,uint,i8,i8,i16,i32) i16) fn(uint,uint,uint,uint,uint,uint,uint,uint,i8,i8,i16,i32) i16

packed_call(a,b,c,d,e,f,g,h uint,u,v i8,w i16,x i32) i16:
 if a+b+c+d+e+f+g+h!=36||u!=-11||v!=23||w!=-3003||x!=70123: return 83
 -1027

main() int uses mem:
 cb=probe(packed_call)
 if (cb as *byte)!=(packed_call as *byte): return 63
 if cb(1,2,3,4,5,6,7,8,-11,23,-3003,70123)!=-1027: return 64
 0
""",
        """typedef short (*callback)(unsigned long long, unsigned long long, unsigned long long, unsigned long long,
                           unsigned long long, unsigned long long, unsigned long long, unsigned long long,
                           signed char, signed char, short, int);
callback probe(callback f) { return f(1, 2, 3, 4, 5, 6, 7, 8, -11, 23, -3003, 70123) == -1027 ? f : 0; }
""",
    ),
    "erased_integer": (
        """extern probe(cb *byte) int

pick(n i32) int:
 if n==-17: return 98
 42

main() int uses mem:
 if probe(pick as *byte)!=98: return 66
 0
""",
        """typedef long (*callback)(int);
long probe(void *p) { return ((callback)p)(-17); }
""",
    ),
    "erased": (
        """extern probe(cb *byte) f32

sum(a f32,b i8) f32: a+(b as f32)

main() int uses mem:
 if probe(sum as *byte)!=-10.5: return 65
 0
""",
        """typedef float (*callback)(float, signed char);
float probe(void *f) { return ((callback)f)(2.5f, -13); }
""",
    ),
    "bool_fp_typed": (
        """extern probe(cb fn(f32,bool) i32) fn(f32,bool) i32

score(n f32,active bool) i32:
 if n!=2.5: return 2
 if active: 73 else: 71

main() int uses mem:
 cb=probe(score)
 if (cb as *byte)!=(score as *byte): return 67
 if cb(2.5,true)!=73||cb(2.5,false)!=71: return 68
 0
""",
        """typedef int (*callback)(float, _Bool);
callback probe(callback f) { return f(2.5f, 0) == 71 ? f : 0; }
""",
    ),
    "bool_packed": (
        """extern probe(cb fn(uint,uint,uint,uint,uint,uint,uint,uint,bool,bool,bool) i32) fn(
 uint,uint,uint,uint,uint,uint,uint,uint,bool,bool,bool) i32

score(a,b,c,d,e,f,g,h uint,x,y,z bool) i32:
 if a+b+c+d+e+f+g+h==36&&!x&&y&&!z: 73 else: 2

main() int uses mem:
 cb=probe(score)
 if (cb as *byte)!=(score as *byte): return 71
 if cb(1,2,3,4,5,6,7,8,false,true,false)!=73: return 72
 0
""",
        """typedef unsigned long long word;
typedef int (*callback)(word, word, word, word, word, word, word, word, _Bool, _Bool, _Bool);
callback probe(callback f) { return f(1, 2, 3, 4, 5, 6, 7, 8, 0, 1, 0) == 73 ? f : 0; }
""",
    ),
    "bool_register": (
        """extern probe(cb fn(bool) i32) i32

score(active bool) i32: if active: 2 else: 73

main() int uses mem: if probe(score)==73: 0 else: 74
""",
        r"""__asm__(".text\n"
        ".p2align 2\n"
        ".globl _probe\n"
        "_probe:\n"
        "mov x1, x0\n"
        "mov x0, #0x100000000\n"
        "br x1\n");
""",
    ),
}


def check(qq, clang, work, runner, ld):
    work.mkdir(parents=True, exist_ok=True)
    empty = work / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1",
                "QQ_HOME": str(work / "home"), "TMPDIR": str(work)}
    for name, (source, provider) in CASES.items():
        case = work / name
        case.mkdir()
        entry, callee, obj = (case / path for path in ("main.qq", "callee.c", "callee.o"))
        entry.write_text(source, encoding="ascii")
        callee.write_text(provider, encoding="ascii")
        cc = [clang, "--target=arm64-apple-macos11", "-O2", "-ffreestanding", "-fno-stack-protector",
              "-Wall", "-Wextra", "-Werror"]
        subprocess.run([*cc, "-c", callee, "-o", obj], check=True, timeout=45)
        dylib = f"lib{LIB}.dylib"
        install_name = f"@loader_path/{dylib}"
        if ld:
            subprocess.run([ld, "-arch", "arm64", "-platform_version", "macos", "11.0", "11.0",
                            "-dylib", "-adhoc_codesign", "-install_name", install_name,
                            obj, "-o", case / dylib], check=True, timeout=45)
        elif runner is not None:
            subprocess.run([*cc, "-dynamiclib", "-nostdlib", f"-Wl,-install_name,{install_name}",
                            obj, "-o", case / dylib], check=True, timeout=45)
        for mode, flags in (("checked", ()), ("debug", ("--release", "-g")), ("release", ("--release",))):
            image, plain, receipt = (case / f"{mode}{ext}" for ext in ("", ".plain", ".json"))
            command = [qq, "build", "-t", TARGET, "-l", LIB, *flags, entry]
            subprocess.run([*command, "--verify-output", "--receipt", receipt, "-o", image],
                           cwd=case, env=settings, check=True, timeout=45)
            verified_artifact(receipt.read_bytes(), image, TARGET, "--release" in flags)
            subprocess.run([*command, "-o", plain], cwd=case, env=settings, check=True, timeout=45)
            actual = image.read_bytes()
            if plain.read_bytes() != actual or read_macho(actual)[3] != [b"_probe"]:
                raise ValueError(f"{name}/{mode}: unexpected image or import table")
            got = emulate(actual, obj.read_bytes())
            if got:
                raise ValueError(f"{name}/{mode}: emulated callback returned {got}")
            if runner is not None:
                subprocess.run([*runner, image], cwd=case, check=True, timeout=45)
            print(f"PASS {name}/{mode}")

    # Aliases can share an import slot while requiring separate ABI checks.
    # The callback error must precede the missing library diagnostic.
    source = work / "aliases.qq"
    source.write_text("""struct Pair: x,y int
extern "probe" scalar() int
extern "probe" visit(cb fn(Pair) int) int
first(p Pair) int: p.x
main() int uses mem: scalar()+visit(first)
""", encoding="ascii")
    output, receipt = work / "aliases", work / "aliases.json"
    command = [qq, "build", "-t", TARGET, "-L", str(empty), "-lmissing", source,
               "--verify-output", "--receipt", receipt, "-o", output]
    result = subprocess.run(command, cwd=work, env=settings, capture_output=True, timeout=45)
    if (result.returncode != 1 or output.exists() or receipt.exists() or result.stdout
            or b"aarch64 extern callbacks require scalar" not in result.stderr):
        raise ValueError(f"Unexpected alias diagnostic {result!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--ld", help="link fixture dylibs with this cross linker")
    parser.add_argument("--out-dir", type=Path, help="keep images and receipts here")
    args = parser.parse_args()
    if not __debug__:
        parser.error("the shared Mach-O emulator requires Python assertions")
    runner = direct_runner(TARGET, ROOT)
    with tempfile.TemporaryDirectory(prefix="qq-arm64-darwin-callbacks-") as tmp:
        folder = (args.out_dir or Path(tmp)).resolve()
        check(args.qq.resolve(), args.clang, folder, runner, args.ld)


if __name__ == "__main__":
    main()
