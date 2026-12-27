#!/usr/bin/env python3
"""Check C11 slice arguments and results against a public header."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from seed_fixture import seed_copy

ROOT = Path(__file__).resolve().parents[1]
API = """\
inspect_text(s str) str: s
trim_bytes(b bytes) bytes: b
trim_slice(b []byte) []byte: b
read_slice(b const []byte) const []byte: b
count_flags(flags const []bool) uint: flags.len
update_words(words []word) uint: words.len
read_words(words const []word) uint: words.len
read_float(values const []f32) f32: 0.0
"""
PROGRAM = "\n".join(f"extern {line.split(':')[0]}" for line in API.splitlines()) + """
main() int uses mem:
 raw byte[4] = [12, 0, 55, 99]
 if inspect_text("abcd") != "bcd": return 1
 tail = trim_bytes(raw[..])
 if tail.len != 3 || tail[1] != 55: return 2
 tail[1] = 73
 if raw[2] != 73: return 3
 headless = trim_slice(raw[..])
 if headless.len != 2 || headless[0] != 73: return 4
 headless[1] = 27
 if raw[3] != 27: return 5
 read = read_slice(raw[..])
 if read.len != 1 || read[0] != 27: return 6
 flags = [true, false, true]
 if count_flags(flags[..]) != 2: return 7
 words = [3 as word, 7 as word, 11 as word]
 if update_words(words[..]) != 22 || words[0] != 4: return 8
 if read_words(words[..]) != 22: return 9
 numbers = [1.5 as f32, 2.25 as f32]
 if read_float(numbers[..]) != 3.75 as f32: return 10
 0
"""
COMPANION = """\
#include "libapi.h"

qq_str inspect_text(qq_str s) {
    if (s.len != 4 || s.ptr[0] != 'a') return (qq_str){0};
    return (qq_str){s.ptr + 1, s.len - 1};
}
qq_bytes trim_bytes(qq_bytes b) {
    if (b.len != 4 || b.ptr[1] != 0) return (qq_bytes){0};
    return (qq_bytes){b.ptr + 1, b.len - 1};
}
qq_slice_u8 trim_slice(qq_slice_u8 b) {
    if (b.len != 4 || b.ptr[2] != 73) return (qq_slice_u8){0};
    return (qq_slice_u8){b.ptr + 2, b.len - 2};
}
qq_cslice_u8 read_slice(qq_cslice_u8 b) {
    if (b.len != 4 || b.ptr[3] != 27) return (qq_cslice_u8){0};
    return (qq_cslice_u8){b.ptr + 3, b.len - 3};
}
uint64_t count_flags(qq_cslice_bool a) {
    return a.len == 3 ? a.ptr[0] + a.ptr[1] + a.ptr[2] : 0;
}
uint64_t update_words(qq_slice_u32 a) {
    return a.len == 3 ? ++a.ptr[0] + a.ptr[1] + a.ptr[2] : 0;
}
uint64_t read_words(qq_cslice_u32 a) {
    return a.len == 3 ? a.ptr[0] + a.ptr[1] + a.ptr[2] : 0;
}
float read_float(qq_cslice_f32 a) {
    return a.len == 2 ? a.ptr[0] + a.ptr[1] : 0;
}
"""
SYMBOL_TYPES = {
    "inspect_text": "qq_str (*)(qq_str)",
    "trim_bytes": "qq_bytes (*)(qq_bytes)",
    "trim_slice": "qq_slice_u8 (*)(qq_slice_u8)",
    "read_slice": "qq_cslice_u8 (*)(qq_cslice_u8)",
    "count_flags": "uint64_t (*)(qq_cslice_bool)",
    "update_words": "uint64_t (*)(qq_slice_u32)",
    "read_words": "uint64_t (*)(qq_cslice_u32)",
    "read_float": "float (*)(qq_cslice_f32)",
}


def run(command, root, settings):
    result = subprocess.run(command, cwd=root, env=settings, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise SystemExit(f"{subprocess.list2cmdline(map(os.fspath, command))}\n{result.stdout}{result.stderr}")


def check(root, qq, seed, compilers):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    (root / "api.qq").write_text(API, encoding="utf-8")
    (root / "program.qq").write_text(PROGRAM, encoding="utf-8")
    (root / "companion.c").write_text(COMPANION, encoding="utf-8")
    run([qq, "build", "-t", "staticlib", "--emit-header", "-o", "libapi.a", "api.qq"], root, settings)
    for stage, compiler in (("stage0", seed), ("selfhost", qq)):
        check_stage(root, stage, compiler, compilers, settings)


def check_stage(root, stage, compiler, compilers, settings):
    run([compiler, "build", "-t", "c11", "-o", "program.c", "program.qq"], root, settings)
    aliases = {symbol: name for name, symbol in re.findall(
        r'\b((?:qq_ext|qqx_)\d+)\([^\n;]*\)\s+QQ_SYM\("([^"]+)"\);',
        (root / "program.c").read_text(encoding="utf-8"),
    )}
    assert aliases.keys() == SYMBOL_TYPES.keys(), aliases
    assertions = "".join(
        f'_Static_assert(_Generic(&{aliases[name]}, {typ}:1, default:0), "{name} C type");\n'
        for name, typ in SYMBOL_TYPES.items()
    )
    for first, second in (("program.c", "libapi.h"), ("libapi.h", "program.c")):
        source = f"with-{first}.c"
        (root / source).write_text(f'#include "{first}"\n#include "{second}"\n' + assertions, encoding="utf-8")
        for cc, args, runner in compilers:
            flags = ["-std=c11", "-O2", "-fno-strict-aliasing", "-pedantic-errors"]
            binary = root / "check.exe"
            run([cc, *flags, *args, source, "companion.c", "-o", binary], root, settings)
            run([*runner, binary], root, settings)
            print(f"PASS {stage} {cc} {first} first: {len(aliases)} declarations and C round trips")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--seed", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    compilers = [(cc, [], []) for cc in ("gcc", "clang") if shutil.which(cc)]
    if not compilers:
        parser.error("GCC or Clang is required")
    with tempfile.TemporaryDirectory(prefix="qq-ffi-direct-slices-") as tmp:
        root = Path(tmp)
        check(root, args.qq.resolve(), seed_copy(root, args.seed.resolve()), compilers)


if __name__ == "__main__":
    main()
