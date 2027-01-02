#!/usr/bin/env python3
"""Check C and C++ headers when source field and type names collide."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from seed_fixture import seed_copy

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
import user/str as first
import user/std_str as second
import user/std_str_4 as occupied
import std/str as text
import user/std_str_5 as later
import more/user/std_str_5 as last
sdk_size(x const *text.Buf) uint: x.n
later_size(x const *later.Buf) uint: x.n
last_size(x const *last.Buf) uint: x.n
struct MacroFields: UINT64_MAX byte, value uint, UINT8_C uint
roundtrip(input MacroFields) MacroFields: input
struct Platforms:
 linux,unix,qqf_0,sun,sparc,mips int
 WIN32 int, WIN64 int, WINNT int, MIPSEB int, MIPSEL int
 TARGET_OS_MAC int, TARGET_IPHONE_SIMULATOR int, TARGET_OS_VENDOR int
platforms(linux,unix,sun int,WIN32 int) Platforms: Platforms{linux,unix,11,sun,13,17,WIN32,19,23,37,41,43,47,53}
i386(n int) int: n+3
packed struct Wire: tag byte, data u32
struct Options: IN int, qqf_0 int, OUT int, OPTIONAL int, ERROR int, QQ_STATIC int, QQ_ABI_PACKED int
IN(OUT int) int: OUT+1
ERROR(x Options) int: x.IN+x.OUT+x.OPTIONAL+x.ERROR
WIN32(n int) int: n+1
max(n int) int: n+2
CreateFile(n int) int: n+3
struct GetObject: CreateFile int, NO_ERROR int
capture(CreateFile int,CreateFileA int,NO_ERROR int) GetObject: GetObject{CreateFile,CreateFileA+NO_ERROR}
TARGET_IPHONE_SIMULATOR(x Wire) u32: x.data
struct Item: value int
struct Pair:
 Item Item
 rest Item[2]
struct Ref:
 Item const *Item
 other const *Item
struct Text:
 qq_str str
 other str
struct ByteView:
 qq_slice_u8 bytes
 qq_bytes bytes
struct ptr: value int
slice_value(s const []ptr) int: s[0].value
first_size(xs const []str) uint: xs[0].len
flip_text(xs []str):
 xs[0]=xs[1]
make_pair(a, b, c int) Pair: Pair{Item=Item{value=a}, rest=[Item{value=b}, Item{value=c}]}
pair_values(a Pair) int: a.Item.value + 10*a.rest[0].value + 100*a.rest[1].value
ref_values(a const *Ref) int uses mem: a.Item.value + 10*a.other.value
text_values(a Text) int: a.qq_str.len as int + 10*a.other.len as int
byte_values(a ByteView) int: a.qq_slice_u8.len as int + 10*a.qq_bytes.len as int
QQ_ABI_TYPE(n int) int: n+1
QQ_EXPORT(n int) int: n+2
QQ_STATIC(n int) int: n+3
QQ_API(n int) int: n+4
QQ_STR_DEFINED(x str) uint: x.len
QQ_SLICE_u8_DEFINED(x []byte) uint: x.len
"""

LEGACY_TYPES = """\
#ifndef QQ_STR_DEFINED
#define QQ_STR_DEFINED
typedef struct {
    const uint8_t *ptr;
    uint64_t len;
} qq_str;
#endif

#ifndef QQ_SLICE_u8_DEFINED
#define QQ_SLICE_u8_DEFINED
typedef struct {
    uint8_t *ptr;
    uint64_t len;
} qq_slice_u8;
typedef qq_slice_u8 qq_bytes;
#endif
"""

CALLER_MACRO = "#define QQ_ABI_TYPE(n) ((n) + 41)\n"
CHECK_CALLER_MACRO = """\
#ifndef QQ_ABI_TYPE
#error Generated header removed QQ_ABI_TYPE
#elif QQ_ABI_TYPE(1) != 42
#error Generated header replaced QQ_ABI_TYPE
#endif
#undef QQ_ABI_TYPE
"""

CONSUMER = """\
#ifdef QQ_ABI_TYPE
#error ABI type helper leaked into the consumer
#endif
#ifdef QQ_ABI_PACKED
#error Packing helper leaked into the consumer
#endif
int main(void) {
    std_str_5_Buf a = {3};
    user_std_str_5_Buf b = {7};
    user_std_str_5_6_Buf c = {11};
    if (sdk_size(&a) != 3 || later_size(&b) != 7 || last_size(&c) != 11) return 1;
    MacroFields input = {3, 7, 11};
    MacroFields output = roundtrip(input);
    if (output.qqf_0 != 3 || output.value != 7 || output.qqf_2 != 11) return 2;
    Platforms os = platforms(3, 7, 29, 31);
    if (os.qqf_0_ != 3 || os.qqf_1 != 7 || os.qqf_2 != 11) return 7;
    if (os.qqf_3 != 29 || os.qqf_4 != 13 || os.qqf_5 != 17) return 8;
    if (os.qqf_6 != 31 || os.qqf_7 != 19 || os.qqf_8 != 23) return 9;
    if (os.qqf_9 != 37 || os.qqf_10 != 41 || os.qqf_11 != 43 || os.qqf_12 != 47 || os.TARGET_OS_VENDOR != 53) return 10;
#undef IN
#undef OUT
#undef OPTIONAL
#undef ERROR
    Options opts = {2, 3, 5, 7, 11, 13, 17};
    if (opts.IN != 2 || opts.qqf_1 != 3 || opts.OUT != 5 || opts.OPTIONAL != 7 || opts.ERROR != 11) return 11;
    if (opts.QQ_STATIC != 13 || opts.QQ_ABI_PACKED != 17) return 13;
    if (CreateFile(39) != 42 || QQ_EXPORT(40) != 42 || QQ_STATIC(39) != 42 || QQ_API(38) != 42) return 12;
#undef GetObject
#undef NO_ERROR
    GetObject obj = capture(2, 3, 5);
    if (obj.CreateFile != 2 || obj.NO_ERROR != 8) return 14;
    Pair pair = make_pair(3, 7, 11);
    if (pair.Item.value != 3 || pair.rest[1].value != 11 || pair_values(pair) != 1173) return 3;
    Ref ref = {&pair.Item, &pair.rest[0]};
    if (ref.Item->value != 3 || ref_values(&ref) != 73) return 4;
    uint8_t data[3] = {'a', 'b', 'c'};
    Text text = {{data, 3}, {data, 2}};
    ByteView view = {{data, 3}, {data, 2}};
    if (text.qq_str.len != 3 || text_values(text) != 23) return 5;
    if (view.qq_slice_u8.len != 3 || view.qq_bytes.len != 2 || byte_values(view) != 23) return 6;
    const qq_str labels[] = {text.qq_str, text.other};
    qq_cslice_str input_text = {labels, 2};
    qq_str writable[] = {text.qq_str, text.other};
    qq_slice_str output_text = {writable, 2};
    flip_text(output_text);
    if (first_size(input_text) != 3 || output_text.ptr[0].len != 2) return 15;
    ptr element = {29};
    qq_cslice_ptr slice = {&element, 1};
    return slice.ptr->value != 29 || slice_value(slice) != 29 || QQ_ABI_TYPE(41) != 42 || i386(8) != 11;
}
"""


def check(qq: Path, source: Path, out: Path, root: Path, compilers: list[tuple[str, str]]) -> None:
    env = dict(os.environ, QQ_STD=str(root / "sdk"))
    result = subprocess.run(
        [str(qq), "build", "-t", "staticlib", "--emit-header", "-o", str(out), str(source)],
        cwd=root, env=env, text=True, capture_output=True, timeout=60,
    )
    if result.returncode != 0:
        raise SystemExit(f"{qq.name} staticlib failed: {result.stdout}{result.stderr}")
    header = out.with_suffix(".h")
    if not header.exists():
        raise SystemExit(f"{qq.name} did not emit {header.name}")
    contents = header.read_text(encoding="utf-8")
    platforms = ("linux", "unix", "sun", "sparc", "mips", "MIPSEB", "MIPSEL",
                 "WIN32", "WIN64", "WINNT", "TARGET_OS_MAC", "TARGET_IPHONE_SIMULATOR")
    for field in ("UINT64_MAX", "UINT8_C", *platforms):
        if f"/* qq field {field} */" not in contents:
            raise SystemExit(f"{qq.name} header omitted source field {field}:\n{contents}")
    # Exercise predefined identifiers even on hosts with strict defaults.
    macros = list(enumerate((*platforms, "i386", "IN", "OUT", "OPTIONAL", "ERROR"), 31))
    override = "".join(f"#undef {name}\n#define {name} {value}\n" for value, name in macros)
    changed = " || ".join(f"{name} != {value}" for value, name in macros)
    check = f"#if {changed}\n#error changed platform macros\n#endif\n#undef i386\n"
    # The caller controls this macro on either side of the include.
    override += "#define QQ_EXPORT 17\n#define QQ_API extern\n#define QQ_STATIC 1\n"
    override += "#undef CreateFile\n#define CreateFile CreateFileA\n#define GetObject GetObjectA\n#define NO_ERROR 0\n"
    override += "#undef max\n#define max(a,b) ((a) + (b))\n#define QQ_ABI_PACKED\n"
    check += "#if QQ_EXPORT != 17 || QQ_STATIC != 1 || !defined(QQ_API)\n#error changed controls\n#endif\n"
    check += "#undef QQ_EXPORT\n#undef QQ_STATIC\n#undef QQ_API\n"
    check += "#if !defined(CreateFile) || !defined(GetObject) || !defined(NO_ERROR)\n#error lost SDK alias\n#endif\n#undef CreateFile\n"
    check += "#if max(3,4) != 7\n#error changed max macro\n#endif\n#undef max\n"
    check += "#ifndef QQ_ABI_PACKED\n#error packing macro lost\n#endif\n"
    check += "#undef QQ_ABI_PACKED\ntypedef char packed_size[sizeof(Wire) == 5 && offsetof(Wire, data) == 1 ? 1 : -1];\n"
    # Compile the actual DLL wrappers too. Including a header alone only
    # exercises the public declarations.
    wrappers = root / (out.stem + "_dll.c")
    subprocess.run([str(qq), "build", "-t", "dll", "-o", str(wrappers), str(source)],
                   cwd=root, env=env, check=True, timeout=60)
    for compiler, standard in compilers:
        cpp = standard == "c++11"
        if not cpp:
            defines = ["-DWIN32=1", "-DTARGET_IPHONE_SIMULATOR=1", "-DIN=", "-DOUT=", "-DERROR=0",
                       "-Dmax(a,b)=((a)+(b))", "-DCreateFile=CreateFileA", "-DGetObject=GetObjectA", "-DNO_ERROR=0"]
            subprocess.run([compiler, "-std=gnu11", *defines, "-fsyntax-only", str(wrappers)],
                           cwd=root, check=True, timeout=30)
        consumer = out.with_suffix(".cpp" if cpp else ".c")
        executable = out.with_suffix(".test")
        includes = [("file scope", f'#include "{header.name}"\n')]
        if cpp:
            (root / "previous_types.h").write_text(LEGACY_TYPES, encoding="utf-8")
            includes.append((
                "within a namespace",
                '#include <stddef.h>\n#include <stdint.h>\nnamespace bindings {\n'
                f'#include "previous_types.h"\n#include "{header.name}"\n'
                '}\nusing namespace bindings;\n',
            ))
        flags = [compiler, f"-std={standard}", "-pedantic-errors", "-Wall", "-Wextra", "-Werror"]
        for scope, preamble in includes:
            text = CALLER_MACRO + override + preamble + CHECK_CALLER_MACRO + check + CONSUMER
            consumer.write_text(text, encoding="utf-8")
            syntax = subprocess.run(
                [*flags, "-fsyntax-only", str(consumer)], cwd=root, text=True, capture_output=True, timeout=30,
            )
            if syntax.returncode != 0:
                raise SystemExit(f"{compiler} did not preserve the caller macro {scope}: {syntax.stderr}")
            consumer.write_text(preamble + "#undef i386\n" + CONSUMER, encoding="utf-8")
            linked = subprocess.run(
                [*flags, str(consumer), str(out), "-lm", "-o", str(executable)],
                cwd=root, text=True, capture_output=True, timeout=30,
            )
            if linked.returncode != 0:
                raise SystemExit(f"{compiler} rejected {qq.name} header {scope}: {linked.stderr}")
            result = subprocess.run([str(executable)], cwd=root, capture_output=True, timeout=30)
            if result.returncode != 0:
                raise SystemExit(f"{compiler} field round-trip {scope} returned {result.returncode}")
            print("PASS", qq.name, compiler, standard, "generated header fields", scope)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", action="append", default=[])
    parser.add_argument("--cxx", action="append", default=[])
    args = parser.parse_args()
    cc = args.cc or [tool for tool in ("gcc", "clang") if shutil.which(tool)]
    cxx = args.cxx or [tool for tool in ("g++", "clang++") if shutil.which(tool)]
    if not cc:
        raise SystemExit("no C compiler found")
    compilers = [(tool, "c11") for tool in cc] + [(tool, "c++11") for tool in cxx]
    with tempfile.TemporaryDirectory(prefix="qq-header-fields-") as folder:
        root = Path(folder)
        # The SDK loads fourth, after its first numbered prefix is taken.
        # Two later modules then request the SDK's chosen prefix.
        for mod in ("user/str", "user/std_str", "user/std_str_4", "sdk/str", "user/std_str_5", "more/user/std_str_5"):
            file = root / f"{mod}.qq"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("struct Buf: n uint\n", encoding="utf-8")
        source = root / "header_fields.qq"
        source.write_text(SOURCE, encoding="utf-8")
        qq = args.qq.resolve()
        paired_qqc = seed_copy(root, args.qqc.resolve(), forward_to=qq)
        for route, executable in (("selfhost", qq), ("stage0_dispatch", paired_qqc)):
            check(executable, source, root / f"{route}.a", root, compilers)


if __name__ == "__main__":
    main()
