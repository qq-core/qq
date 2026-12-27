#!/usr/bin/env python3
"""Check C11 types for string and slice fields in records passed by value."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from seed_fixture import seed_copy

ROOT = Path(__file__).resolve().parents[1]
RECORD = "struct ViewBundle: title str, tags const []str, words [2]const []word, data []byte\n"
API = RECORD + "export_view(view ViewBundle) ViewBundle: view\n"
PROGRAM = RECORD + """\
extern consume_view(view ViewBundle, cb fn(ViewBundle) ViewBundle) ViewBundle
relay(view ViewBundle) ViewBundle:
 out=view
 out.title="round trip"
 out
main() int uses mem:
 tags=["two","words"]
 words=[13 as word,17 as word]
 data=[5 as byte,7 as byte]
 first=words[..1]
 last=words[1..]
 view=ViewBundle{title="heading",tags=tags[..],words=[first,last],data=data[..]}
 out=consume_view(view,relay)
 if out.title!="round trip" || out.tags.len!=1 || out.tags[0]!="words": return 1
 if out.words[0][0]!=13 || out.words[1][0]!=17 || out.data[0]!=11 || data[0]!=11: return 2
 0
"""
COMPANION = """\
#include "libapi.h"

ViewBundle consume_view(ViewBundle view, ViewBundle (*relay)(ViewBundle)) {
    view.tags.ptr++;
    view.tags.len--;
    view.data.ptr[0] = 11;
    return relay(view);
}
"""
CHECKED = """\
#include "program.c"
#define FIELD(name) (((struct ViewBundle *)0)->name.ptr)
_Static_assert(_Generic(FIELD(title), const uint8_t *:1, default:0), "string field C type");
_Static_assert(_Generic(FIELD(tags), const qq_str *:1, default:0), "read-only string slice field C type");
_Static_assert(_Generic(&(((struct ViewBundle *)0)->words), qq_cslice_u32 (*)[2]:1, default:0),
               "word slice array C type");
_Static_assert(_Generic(FIELD(words[0]), const uint32_t *:1, default:0), "read-only word slice field C type");
_Static_assert(_Generic(FIELD(data), uint8_t *:1, default:0), "writable byte slice field C type");
"""


def run(args, cwd, settings, source=None):
    result = subprocess.run(args, cwd=cwd, env=settings, input=source, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise SystemExit(result.stdout + result.stderr or f"exit {result.returncode}: {args}")
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--seed", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--std", type=Path, default=ROOT / "std", help=argparse.SUPPRESS)
    args = parser.parse_args()
    compilers = [cc for cc in ("gcc", "clang") if shutil.which(cc)]
    if not compilers:
        parser.error("GCC or Clang is required")
    settings = dict(os.environ, QQ_STD=str(args.std.resolve()))
    with tempfile.TemporaryDirectory(prefix="qq-ffi-record-slices-") as temp:
        root = Path(temp)
        sources = {"api.qq": API, "program.qq": PROGRAM, "companion.c": COMPANION, "checked.c": CHECKED}
        for name, source in sources.items():
            (root / name).write_text(source, encoding="utf-8")
        run([args.qq.resolve(), "build", "-t", "staticlib", "--emit-header", "-o", "libapi.a", "api.qq"],
            root, settings)
        seed = seed_copy(root, args.seed.resolve())
        run([seed, "build", "-t", "c11", "-o", "program.c", "program.qq"], root, settings)
        for cc in compilers:
            exe = root / f"check-{cc}.exe"
            flags = ["-std=c11", "-O2", "-pedantic-errors", "-Werror=incompatible-pointer-types"]
            macros = run([cc, "-dM", "-E", "-x", "c", "-"], root, settings, source="")
            if "#define __GNUC__ " in macros and "#define __clang__ " not in macros:
                flags += ["-flto", "-Werror=lto-type-mismatch"]
            run([cc, *flags, "checked.c", "companion.c", "-o", exe], root, settings)
            run([exe], root, settings)
            print(f"PASS Stage 0 {cc} C record slice field types and by-value callback round trip")


if __name__ == "__main__":
    main()
