#!/usr/bin/env python3
"""Exercise borrowed JSON fields and count allocator calls in generated C11."""

import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from .test_stdlib_inline import ROOT, check, check_linux
else:
    from test_stdlib_inline import ROOT, check, check_linux

SOURCES = (
    "tests/qq/json_view.qq", "tests/qq/json_view_serde.qq", "tests/qq/json_view_patch.qq",
    "tests/qq/json_view_sparse.qq",
)
EXPECTED = Counter({
    (SOURCES[0], "one projection matches JSON lookups across key escapes, duplicates, whitespace and nested values"): 1,
    (SOURCES[0], "rejects invalid suffixes and unknown values even after the last requested field"): 1,
    (SOURCES[0], "null, empty strings, zero and missing keys stay distinct"): 1,
    (SOURCES[0], "unique checks projected keys after unescaping and skips unrelated duplicates"): 1,
    (SOURCES[0], "borrowed values survive a helper call and count the outer object towards the depth limit"): 1,
    (SOURCES[0], "wire names distinguish a decoded key from a literal escape and allow empty keys"): 1,
    (SOURCES[0], "wire name count and uniqueness are checked even on an empty object"): 1,
    (SOURCES[1], "PATCH keeps omissions, clears nulls and replaces optional owners only on success"): 1,
    (SOURCES[1], "optional and required nullable fields distinguish absence and bad values"): 1,
    (SOURCES[1], "a discriminator selects one payload type even when the payload comes first"): 1,
    (SOURCES[1], "typed text returns the original unescaped bytes across a helper boundary"): 1,
    (SOURCES[1], "the raw string decoder preserves missing, nonstrings and escape errors"): 1,
    (SOURCES[2], "sparse updates round-trip omission, null and owned text with wire names"): 1,
    (SOURCES[2], "omission applies only to root fields and explicit empty mappings check the field count"): 1,
    (SOURCES[2], "invalid aliases and late encoding errors leave the output prefix unchanged"): 1,
    (SOURCES[2], "patch distinguishes nested nulls from nonfinite values"): 1,
    (SOURCES[2], "patch buffer rejects unsupported array elements"): 1,
    (SOURCES[3], "recursive updates distinguish empty slices, omitted fields and explicit nulls"): 1,
    (SOURCES[3], "sparse containers preserve positions and roll back late value errors"): 1,
    (SOURCES[3], "aliases check every field of visited records and allow scoped name swaps"): 1,
    (SOURCES[3], "patch and sparse updates count both records and vectors toward the limit"): 1,
})

PROGRAM = r"""import std/json_view: Field,read,read_as,required,optional,raw
import std/str
extern mark(phase uint) uses mem

enum Kind: ready,other
struct Record: op,t,d,s Field

probe(doc str) uint! uses panic mem:
 r=read<Record>(doc,unique=true)?
 mapped=read_as<Record>(doc,["op","t","d","s"],unique=true)?
 assert(required(mapped.d)?.ptr==required(r.d)?.ptr)
 assert(r.t.tag<Kind>()?==Kind.ready)
 assert(r.s.is_null()&&optional(r.s)==none&&(raw(r.s)??"")=="null")
 data=required(r.d)?
 payload="{\"a\":[4,\"x\"]}"
 end=doc.len-1
 assert(data==payload&&data.ptr==doc[end-payload.len..end].ptr)
 data.len+required(r.op)?.len

main() int! uses mem panic alloc:
 mark(0)
 buf=str.buf_from("{\"o\\u0070\":3,\"t\":\"re\\u0061dy\",\"s\":null,\"d\":{\"a\":[4,\"x\"]}}")
 doc=buf.as_str()
 count=0
 mark(1)
 for _..10000: count+=probe(doc)?
 mark(2)
 assert(count==140000)
 0
"""

OBSERVER = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

// Count setup separately so a missing linker wrapper cannot pass as zero allocations.
static uint64_t calls, previous;
void mark(uint64_t phase) {
    if (phase == 1 && calls == previous) _Exit(92);
    if (phase == 2) {
        if (calls != previous) _Exit(91);
        puts("observed");
    }
    previous = calls;
}

void *__real_malloc(size_t);
void *__real_calloc(size_t, size_t);
void *__real_realloc(void *, size_t);
void *__real_aligned_alloc(size_t, size_t);
void *__wrap_malloc(size_t n) { ++calls; return __real_malloc(n); }
void *__wrap_calloc(size_t n, size_t m) { ++calls; return __real_calloc(n, m); }
void *__wrap_realloc(void *p, size_t n) { ++calls; return __real_realloc(p, n); }
void *__wrap_aligned_alloc(size_t a, size_t n) { ++calls; return __real_aligned_alloc(a, n); }
"""


def allocations(compiler: Path, path: Path) -> None:
    # The compiler expects an output path with no symlink components.
    path = path.resolve()
    src, out, observer, exe = (path / name for name in ("view.qq", "view.c", "observer.c", "view"))
    src.write_text(PROGRAM)
    observer.write_text(OBSERVER)
    subprocess.run([compiler.resolve(), "build", "--release", "-t", "c11", src, "-o", out],
                   env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
    subprocess.run(["clang", "-std=c11", "-O2", "-pthread", out, observer,
                    "-Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc,--wrap=aligned_alloc",
                    "-lm", "-o", exe], check=True, timeout=30)
    result = subprocess.run([exe], stdout=subprocess.PIPE, text=True, timeout=10)
    if result.returncode == 92:
        raise ValueError(f"{compiler.name} did not observe the input buffer allocation")
    if result.returncode == 91:
        raise ValueError(f"{compiler.name} allocated during JSON projection")
    result.check_returncode()
    if result.stdout != "observed\n":
        raise ValueError(f"{compiler.name} did not finish the allocation probe")
    print(f"PASS {compiler.name} C11 borrowed payload and zero allocator calls in 10000 pairs of projections")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    strict_source = "tests/qq/json_view_strict.qq"
    sources = (*SOURCES, strict_source)
    expected = EXPECTED + Counter((strict_source, name) for name in (
        "strict views distinguish missing and null and keep the original bytes",
        "strict mapped views compare decoded keys, including empty and literal escapes",
        "the empty strict schema accepts only an empty object",
    ))
    for compiler, target, strict in ((args.qqc, "interp", False), (args.qqc, "native", False),
                                     (args.qq, "interp", True), (args.qq, "native", False)):
        count = check(compiler, target, strict, sources, expected)
        print(f"PASS {compiler.name} {target} {count} JSON view cases", flush=True)
    check_linux(args.qq, "JSON view cases", sources, expected)
    if not sys.platform.startswith("linux"):
        print("SKIP JSON allocation probe needs Linux linker wrapping")
        return
    for compiler in (args.qqc, args.qq):
        with tempfile.TemporaryDirectory() as tmp:
            allocations(compiler, Path(tmp))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAIL json_view {error}", file=sys.stderr)
        raise SystemExit(1)
