#!/usr/bin/env python3
"""Check C11 views in extern and callback signatures against a public header."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from ffi_views import view_checks
from seed_fixture import seed_copy

ROOT = Path(__file__).resolve().parents[1]
CALLBACK_API = """\
public_text(s str) str: s
public_views(labels const []str, words const []word, data bytes) uint: labels.len + words.len + data.len
"""
CALLBACK_PROGRAM = """\
extern check_text(cb fn(str) str) uint
extern foreign_text() fn(str) str
extern check_labels(cb fn(str, const []str) uint) uint
extern foreign_words() fn() fn(str) const []word
extern check_bytes(a fn(bytes) uint, b fn([]byte) uint) uint
trim_start(s str) str: s[1..]
apply_text(cb fn(str) str, s str) str: cb(s)
match_label(key str, labels const []str) uint:
 if labels.len != 2 || labels[1] != key: return 0
 labels[0].len
first_byte(data const []byte) uint: data[0] as uint
discarded() *byte uses mem: first_byte as *byte
main() int uses mem:
 if check_text(trim_start) != 1: return 1
 cb = foreign_text()
 if cb("body") != "bod": return 2
 if apply_text(trim_start, "leaf") != "eaf": return 3
 if check_labels(match_label) != 3: return 4
 factory = foreign_words()
 lookup = factory()
 words = lookup("pair")
 if words.len != 2 || words[0] != 13 || words[1] != 29: return 5
 if check_bytes(first_byte, first_byte) != 48: return 6
 0
"""
CALLBACK_COMPANION = """\
#include "libapi.h"
typedef qq_str (*text_callback)(qq_str);

uint64_t check_text(text_callback callback) {
    const uint8_t message[] = "trim";
    qq_str result = callback((qq_str){message, 4});
    return result.ptr == message + 1 && result.len == 3;
}
static qq_str trim_end(qq_str s) {
    if (s.len) s.len--;
    return s;
}
text_callback foreign_text(void) { return trim_end; }
uint64_t check_labels(uint64_t (*cb)(qq_str, qq_cslice_str)) {
    const uint8_t first[] = "old", key[] = "next";
    const qq_str labels[] = {{first, 3}, {key, 4}};
    return cb(labels[1], (qq_cslice_str){labels, 2});
}
typedef qq_cslice_u32 (*word_callback)(qq_str);
static qq_cslice_u32 lookup_words(qq_str key) {
    static const uint32_t words[] = {13, 29};
    if (key.len != 4 || key.ptr[0] != 'p') return (qq_cslice_u32){0};
    return (qq_cslice_u32){words, 2};
}
typedef word_callback (*word_factory)(void);
static word_callback word_lookup(void) { return lookup_words; }
word_factory foreign_words(void) { return word_lookup; }
uint64_t check_bytes(uint64_t (*a)(qq_bytes), uint64_t (*b)(qq_slice_u8)) {
    uint8_t data[] = {41, 7};
    return a((qq_bytes){data, 2}) + b((qq_slice_u8){data + 1, 1});
}
"""
CALLBACK_SYMBOL_TYPES = {
    "check_text": "uint64_t (*)(qq_str (*)(qq_str))",
    "foreign_text": "qq_str (*(*)(void))(qq_str)",
    "check_labels": "uint64_t (*)(uint64_t (*)(qq_str, qq_cslice_str))",
    "foreign_words": "qq_cslice_u32 (*(*(*)(void))(void))(qq_str)",
    "check_bytes": "uint64_t (*)(uint64_t (*)(qq_bytes), uint64_t (*)(qq_slice_u8))",
}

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

TEXT_API = """\
tail_text(items const []str) const []str:
 if items.len == 0: return items
 items[1..]
replace_first(items []str) uint uses mem:
 if items.len == 2: items[0] = items[1]
 items.len
"""
TEXT_PROGRAM = """\
extern tail_text(items const []str) const []str
extern replace_first(items []str) uint
main() int uses mem:
 items = ["two", "words"]
 tail = tail_text(items[..])
 if tail.len != 1 || tail[0] != "words": return 1
 if replace_first(items[..]) != 2 || items[0] != "words": return 2
 0
"""
TEXT_COMPANION = """\
#include "libapi.h"

qq_cslice_str tail_text(qq_cslice_str items) {
    if (items.len != 2 || items.ptr[0].len != 3 || items.ptr[0].ptr[0] != 't') return (qq_cslice_str){0};
    return (qq_cslice_str){items.ptr + 1, 1};
}
uint64_t replace_first(qq_slice_str items) {
    if (items.len == 2) items.ptr[0] = items.ptr[1];
    return items.len;
}
"""
TEXT_SYMBOL_TYPES = {
    "tail_text": "qq_cslice_str (*)(qq_cslice_str)",
    "replace_first": "uint64_t (*)(qq_slice_str)",
}
TEXT_CALLER = """\
#include "libapi.h"

int main(void) {
    const uint8_t first[] = {'t', 'w', 'o'}, last[] = {'w', 'o', 'r', 'd', 's'};
    qq_str items[] = {{first, sizeof(first)}, {last, sizeof(last)}};
    qq_cslice_str tail = tail_text((qq_cslice_str){items, 2});
    if (tail.ptr != items + 1 || tail.len != 1) return 1;
    if (replace_first((qq_slice_str){items, 2}) != 2) return 2;
    return items[0].ptr != last || items[0].len != sizeof(last);
}
"""


def run(command, root, settings):
    result = subprocess.run(command, cwd=root, env=settings, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise SystemExit(f"{subprocess.list2cmdline(map(os.fspath, command))}\n{result.stdout}{result.stderr}")


def check(root, qq, seed, compilers):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    fixtures = (
        ("callback", CALLBACK_API, CALLBACK_PROGRAM, CALLBACK_COMPANION, CALLBACK_SYMBOL_TYPES),
        ("scalar", API, PROGRAM, COMPANION, SYMBOL_TYPES),
        ("string", TEXT_API, TEXT_PROGRAM, TEXT_COMPANION, TEXT_SYMBOL_TYPES),
    )
    for kind, api, program, companion, symbol_types in fixtures:
        folder = root / kind
        folder.mkdir()
        (folder / "api.qq").write_text(api, encoding="utf-8")
        (folder / "program.qq").write_text(program, encoding="utf-8")
        (folder / "companion.c").write_text(companion, encoding="utf-8")
        run([qq, "build", "-t", "staticlib", "--emit-header", "-o", "libapi.a", "api.qq"], folder, settings)
        for stage, compiler in (("stage0", seed), ("selfhost", qq)):
            check_stage(folder, stage, compiler, compilers, settings, symbol_types)
        if kind == "string":
            (folder / "caller.c").write_text(TEXT_CALLER, encoding="utf-8")
            for cc, flags, runner in compilers:
                binary = folder / "caller.exe"
                command = [cc, *flags, "-std=c11", "-pedantic-errors", "caller.c", "libapi.a", "-o", binary]
                run(command, folder, settings)
                run([*runner, binary], folder, settings)
                print(f"PASS selfhost {cc}: exported string slice borrow and mutation")


def check_stage(root, stage, compiler, compilers, settings, symbol_types):
    run([compiler, "build", "-t", "c11", "-o", "program.c", "program.qq"], root, settings)
    for source in view_checks(root, stage, "program.c", symbol_types):
        for cc, args, runner in compilers:
            flags = ["-std=c11", "-O2", "-fno-strict-aliasing", "-pedantic-errors"]
            binary = root / "check.exe"
            run([cc, *flags, *args, source, "companion.c", "-o", binary], root, settings)
            run([*runner, binary], root, settings)
            print(f"PASS {stage} {cc} {source}: {len(symbol_types)} declarations and C round trips")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--seed", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    compilers = [(cc, [], []) for cc in ("gcc", "clang") if shutil.which(cc)]
    if not compilers:
        parser.error("GCC or Clang is required")
    with tempfile.TemporaryDirectory(prefix="qq-ffi-direct-slices-") as tmp:
        root = Path(tmp).resolve()
        check(root, args.qq.resolve(), seed_copy(root, args.seed.resolve()), compilers)


if __name__ == "__main__":
    main()
