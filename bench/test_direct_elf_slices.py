#!/usr/bin/env python3
"""Exercise C slice arguments when only one Linux ABI argument register remains."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux")
SONAME = "libqq_slice_abi.so.1"

# Five x86-64 or seven AArch64 integer arguments leave one register free.
# The two-word slice must go entirely on the stack in the corresponding call.
# The trailing argument checks where the backend resumes assigning arguments.
SOURCE = r'''
struct PointerViews: title str, tags const []str, payload []byte
extern "qq_slice_tail5" tail5(a,b,c,d,e uint,items const []str,mark uint) const []str
extern "qq_slice_tail7" tail7(a,b,c,d,e,f,g uint,items const []str,mark uint) const []str
extern "qq_slice_replace" replace(items []str) uint uses mem
extern "qq_slice_opaque" opaque(p const *PointerViews) const *PointerViews
main() int uses io mem:
 items=["zero","one","two","three"]
 second=tail5(2,3,5,7,11,items[..],101)
 if second.len!=3||second[0]!="one"||second[2]!="three": return 71
 third=tail7(13,17,19,23,29,31,37,items[..],103)
 if third.len!=2||third[0]!="two"||third[1]!="three": return 72
 if replace(items[..])!=4||items[0]!="two": return 73
 bytes=[17 as byte,23 as byte]
 item=PointerViews{title="opaque" tags=items[..] payload=bytes[..]}
 if opaque(&item)!=&item: return 74
 puts("slice-abi-ok")
 0
'''

COMPANION = r'''
#include <stdint.h>
#include <string.h>

typedef struct { const uint8_t *ptr; uint64_t len; } qq_str;
typedef struct { const qq_str *ptr; uint64_t len; } qq_cslice_str;
typedef struct { qq_str *ptr; uint64_t len; } qq_slice_str;
struct PointerViews;

qq_cslice_str qq_slice_tail5(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e,
                             qq_cslice_str items, uint64_t mark) {
    if (a != 2 || b != 3 || c != 5 || d != 7 || e != 11 || mark != 101 ||
        items.len != 4 || items.ptr[0].len != 4 || memcmp(items.ptr[0].ptr, "zero", 4) != 0) {
        return (qq_cslice_str){0};
    }
    return (qq_cslice_str){items.ptr + 1, 3};
}

qq_cslice_str qq_slice_tail7(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f, uint64_t g,
                             qq_cslice_str items, uint64_t mark) {
    if (a != 13 || b != 17 || c != 19 || d != 23 || e != 29 || f != 31 || g != 37 || mark != 103 ||
        items.len != 4 || items.ptr[2].len != 3 || memcmp(items.ptr[2].ptr, "two", 3) != 0) {
        return (qq_cslice_str){0};
    }
    return (qq_cslice_str){items.ptr + 2, 2};
}

uint64_t qq_slice_replace(qq_slice_str items) {
    if (items.len == 4) {
        items.ptr[0] = items.ptr[2];
    }
    return items.len;
}

const struct PointerViews *qq_slice_opaque(const struct PointerViews *view) {
    return view;
}
'''


def run(command, *, work, settings):
    result = subprocess.run(command, cwd=work, env=settings, capture_output=True, timeout=60)
    if result.returncode:
        raise SystemExit(f"{command} returned {result.returncode}\n{result.stdout!r}\n{result.stderr!r}")
    return result.stdout


def exercise(qq, target, arm_sysroot, root):
    runner = direct_runner(target, ROOT)
    arm = target == "aarch64-linux"
    if runner is None or (not arm and runner):
        print(f"SKIP {target} needs native Linux or QEMU AArch64")
        return
    sysroot = arm_sysroot if runner else Path("/")
    loader = "lib/ld-linux-aarch64.so.1" if arm else "lib64/ld-linux-x86-64.so.2"
    if not (sysroot / loader).is_file():
        print(f"SKIP {target} needs a glibc loader under {sysroot}")
        return
    gcc = shutil.which("aarch64-linux-gnu-gcc" if runner else "gcc")
    if gcc is None:
        print(f"SKIP {target} needs GCC to build the shared library fixture")
        return
    work = root / target
    empty = work / "empty"
    empty.mkdir(parents=True)
    (work / "main.qq").write_text(SOURCE, encoding="utf-8")
    (work / "slices.c").write_text(COMPANION, encoding="utf-8")
    fixture_env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"}
    run([gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-shared", "-fPIC",
         f"-Wl,-soname,{SONAME}", "slices.c", "-o", SONAME], work=work, settings=fixture_env)
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1", "LC_ALL": "C",
                "TMPDIR": str(work)}
    execution = {"LC_ALL": "C"}
    if runner:
        runner = (*runner, "-L", str(sysroot), "-E", f"LD_LIBRARY_PATH={work}")
    else:
        execution["LD_LIBRARY_PATH"] = str(work)
    for mode, flags in (("checked", ()), ("release", ("--release",))):
        image = work / mode
        receipt = work / f"{mode}.json"
        run([qq, "build", "-t", target, "--verify-output", "--receipt", receipt, *flags,
             f"-l{SONAME}", "-o", image, "main.qq"], work=work, settings=settings)
        verified_artifact(receipt.read_bytes(), image, target, mode == "release")
        output = run([*runner, image], work=work, settings=execution)
        if output != b"slice-abi-ok\n":
            raise SystemExit(f"{target} {mode} returned {output!r}")
        print(f"PASS {target} {mode} C slice arguments and results at the register boundary")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS, action="append")
    parser.add_argument("--aarch64-sysroot", type=Path, default=Path("/usr/aarch64-linux-gnu"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-elf-slices-") as temp:
        for target in dict.fromkeys(args.target or TARGETS):
            exercise(args.qq.resolve(), target, args.aarch64_sysroot.resolve(), Path(temp).resolve())


if __name__ == "__main__":
    main()
