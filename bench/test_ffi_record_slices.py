#!/usr/bin/env python3
"""Check C11 record views, slices of records, and pointer-only forward declarations."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from ffi_views import view_checks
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

POINTER = """\
struct PointerViews: title str, tags const []str, payload []byte
extern retain_view(p const *PointerViews) const *PointerViews
main() int uses mem:
 tags=["heading"]
 payload=[17 as byte]
 item=PointerViews{title="pointer", tags=tags[..], payload=payload[..]}
 if retain_view(&item)!=&item: return 1
 0
"""
POINTER_COMPANION = """\
struct PointerViews;
const struct PointerViews *retain_view(const struct PointerViews *p) { return p; }
"""

READING = "struct Reading: value i32, code byte\n"
ROWS_API = READING + """\
advance_rows(rows []Reading) []Reading: rows
read_rows(rows const []Reading) const []Reading: rows
"""
ROWS_PROGRAM = READING + """\
struct Window: rows []Reading, source const []Reading
extern advance_rows(rows []Reading) []Reading
extern read_rows(rows const []Reading) const []Reading
extern relay_rows(window Window) Window

extern filter_rows(rows const []Reading, cb fn(const []Reading) const []Reading) const []Reading
skip_first(rows const []Reading) const []Reading: rows[1..]

extern score_rows(rows []Reading, cb fn([]Reading) i32) i32
apply_rows(rows []Reading, cb fn([]Reading) i32) i32: cb(rows)
first_value(rows const []Reading) i32: rows[0].value

main() int uses mem:
 data=[Reading{value=13,code=7},Reading{value=31,code=9},Reading{value=43,code=5}]
 tail=advance_rows(data[..])
 if tail.len!=2||tail[0].value!=31||data[0].value!=17: return 1
 tail[1].code=11
 if data[2].code!=11: return 2
 head=read_rows(data[..])
 if head.len!=1||head[0].value!=17: return 3
 other=[Reading{value=53,code=19},Reading{value=59,code=23}]
 out=relay_rows(Window{rows=data[..],source=other[..]})
 if out.rows.len!=2||out.rows[0].code!=9||out.source.len!=1||out.source[0].value!=53: return 4
 filtered=filter_rows(other[..],skip_first)
 if filtered.len!=1||filtered[0].value!=59: return 5
 if score_rows(other[..],first_value)!=59: return 6
 if apply_rows(other[..],first_value)!=53: return 7
 0
"""
ROWS_COMPANION = """\
#include "libapi.h"
struct Window { qq_slice_Reading rows; qq_cslice_Reading source; };

qq_slice_Reading advance_rows(qq_slice_Reading rows) {
    if (rows.len != 3 || rows.ptr[0].value != 13 || rows.ptr[2].code != 5) return (qq_slice_Reading){0};
    rows.ptr[0].value = 17;
    return (qq_slice_Reading){rows.ptr + 1, 2};
}
qq_cslice_Reading read_rows(qq_cslice_Reading rows) {
    if (rows.len != 3 || rows.ptr[2].code != 11) return (qq_cslice_Reading){0};
    return (qq_cslice_Reading){rows.ptr, 1};
}
struct Window relay_rows(struct Window view) {
    if (view.rows.len != 3 || view.source.len != 2 || view.source.ptr[1].code != 23) return (struct Window){0};
    view.rows.ptr++;
    view.rows.len--;
    view.source.len--;
    return view;
}

qq_cslice_Reading filter_rows(qq_cslice_Reading rows, qq_cslice_Reading (*cb)(qq_cslice_Reading)) {
    if (rows.len != 2) return (qq_cslice_Reading){0};
    qq_cslice_Reading tail = cb(rows);
    if (tail.ptr != rows.ptr + 1) return (qq_cslice_Reading){0};
    return tail;
}
int32_t score_rows(qq_slice_Reading rows, int32_t (*cb)(qq_slice_Reading)) {
    if (rows.len != 2) return -1;
    return cb((qq_slice_Reading){rows.ptr + 1, 1});
}
"""
ROWS_CHECKS = """\
#define CHECK_FIELD(view, field, type) _Static_assert(_Generic(((view *)0)->field, type:1, default:0), #view "." #field)
CHECK_FIELD(qq_slice_Reading, ptr, struct Reading *);
CHECK_FIELD(qq_cslice_Reading, ptr, const struct Reading *);
CHECK_FIELD(qq_slice_Reading, len, uint64_t);
CHECK_FIELD(qq_cslice_Reading, len, uint64_t);
CHECK_FIELD(struct Window, rows, qq_slice_Reading);
CHECK_FIELD(struct Window, source, qq_cslice_Reading);
"""
ROWS_TYPES = {
    "advance_rows": "qq_slice_Reading (*)(qq_slice_Reading)",
    "read_rows": "qq_cslice_Reading (*)(qq_cslice_Reading)",
    "relay_rows": "struct Window (*)(struct Window)",
    "filter_rows": "qq_cslice_Reading (*)(qq_cslice_Reading, qq_cslice_Reading (*)(qq_cslice_Reading))",
    "score_rows": "int32_t (*)(qq_slice_Reading, int32_t (*)(qq_slice_Reading))",
}

SLOTS_PROGRAM = READING + """\
extern move_slot(p *[]Reading) *[]Reading
extern read_slot(p const *[]Reading, cb fn(const *[]Reading) const *[]Reading) const *[]Reading
extern move_frozen(p *(const []Reading)) *(const []Reading)
extern nested(p const *const *(const []Reading)) const *const *(const []Reading)
extern label_slot(p const *str) const *str
extern byte_slot(p *[]byte) *[]byte
same(p const *[]Reading) const *[]Reading: p

main() int uses mem:
 data=[Reading{value=5},Reading{value=11},Reading{value=19}]
 rows=data[..]
 if move_slot(&rows)!=&rows||rows.len!=2||rows[0].value!=11: return 1
 if read_slot(&rows,same)!=&rows||data[1].value!=13: return 2
 frozen const []Reading=rows
 if move_frozen(&frozen)!=&frozen||frozen.len!=1||frozen[0].value!=19: return 3
 ref const *(const []Reading)=&frozen
 if nested(&ref)!=&ref: return 4
 label="heading"
 if label_slot(&label)!=&label: return 5
 buf=[1 as byte,2 as byte]
 raw=buf[..]
 if byte_slot(&raw)!=&raw||raw.len!=1||raw[0]!=2: return 6
 0
"""
SLOTS_COMPANION = """\
#include "libapi.h"
qq_slice_Reading *move_slot(qq_slice_Reading *p) {
    p->ptr++;
    p->len--;
    return p;
}
const qq_slice_Reading *read_slot(const qq_slice_Reading *p, const qq_slice_Reading *(*cb)(const qq_slice_Reading *)) {
    p->ptr[0].value += 2;
    return cb(p);
}
qq_cslice_Reading *move_frozen(qq_cslice_Reading *p) {
    p->ptr++;
    p->len--;
    return p;
}
const qq_cslice_Reading *const *nested(const qq_cslice_Reading *const *p) { return p; }
const qq_str *label_slot(const qq_str *p) { return p; }
qq_bytes *byte_slot(qq_bytes *p) {
    p->ptr++;
    p->len--;
    return p;
}
"""
SLOTS_TYPES = {
    "move_slot": "qq_slice_Reading *(*)(qq_slice_Reading *)",
    "read_slot": ("const qq_slice_Reading *(*)(const qq_slice_Reading *, "
                  "const qq_slice_Reading *(*)(const qq_slice_Reading *))"),
    "move_frozen": "qq_cslice_Reading *(*)(qq_cslice_Reading *)",
    "nested": "const qq_cslice_Reading *const *(*)(const qq_cslice_Reading *const *)",
    "label_slot": "const qq_str *(*)(const qq_str *)",
    "byte_slot": "qq_bytes *(*)(qq_bytes *)",
}

COLLISION = """\
import foreign
struct Pair: value i32
struct Labels: names *(const []str), local []Pair, remote const []foreign.Pair
extern consume(p *[]Pair, q *(const []foreign.Pair), labels Labels, cb fn([]Pair) []Pair) i32
relay(rows []Pair) []Pair: rows
main() i32 uses mem:
 text=["item"]
 names const []str=text[..]
 left=[Pair{value=8}]
 right=[foreign.Pair{value=3.5}]
 labels=Labels{names=&names,local=left[..],remote=right[..]}
 consume(0 as *[]Pair,0 as *(const []foreign.Pair),labels,relay)
"""
COLLISION_TYPES = {"consume": "int32_t (*)(Local *, Remote *, struct Labels, Local (*)(Local))"}
COLLISION_CHECK = """\
#if defined(QQ_SLICE_Pair_DEFINED) || defined(QQ_CSLICE_Pair_DEFINED)
#error "ambiguous record names must stay private"
#endif
#define LABELS ((struct Labels *)0)
typedef __typeof__(LABELS->local) Local;
typedef __typeof__(LABELS->remote) Remote;
_Static_assert(_Generic(LABELS->local.ptr, void *:1, default:0), "private writable view");
_Static_assert(_Generic(LABELS->remote.ptr, const void *:1, default:0), "private read-only view");
_Static_assert(_Generic(LABELS->names, qq_cslice_str *:1, default:0), "pointer field type");
_Static_assert(_Generic(((qq_cslice_str *)0)->ptr, const qq_str *:1, default:0), "string element type");
"""


def run(args, cwd, settings, source=None):
    result = subprocess.run(args, cwd=cwd, env=settings, input=source, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise SystemExit(f"exit {result.returncode} from {args}\n{result.stdout}{result.stderr}")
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
        root = Path(temp).resolve()
        sources = {"api.qq": API + ROWS_API, "program.qq": PROGRAM, "companion.c": COMPANION, "checked.c": CHECKED,
                   "pointer.qq": POINTER, "pointer_companion.c": POINTER_COMPANION,
                   "rows.qq": ROWS_PROGRAM, "rows_companion.c": ROWS_COMPANION,
                   "slots.qq": SLOTS_PROGRAM, "slots_companion.c": SLOTS_COMPANION,
                   "foreign.qq": "pub struct Pair: value f64\n",
                   "collision.qq": COLLISION}
        for name, source in sources.items():
            (root / name).write_text(source, encoding="utf-8")
        run([args.qq.resolve(), "build", "-t", "staticlib", "--emit-header", "-o", "libapi.a", "api.qq"],
            root, settings)
        seed = seed_copy(root, args.seed.resolve())
        for stage, compiler in (("Stage 0", seed), ("Selfhost", args.qq.resolve())):
            run([compiler, "build", "-t", "c11", "-o", "program.c", "program.qq"], root, settings)
            run([compiler, "build", "-t", "c11", "-o", "pointer.c", "pointer.qq"], root, settings)
            run([compiler, "build", "-t", "c11", "-o", "rows.c", "rows.qq"], root, settings)
            run([compiler, "build", "-t", "c11", "-o", "slots.c", "slots.qq"], root, settings)
            run([compiler, "build", "-t", "c11", "-o", "collision.c", "collision.qq"], root, settings)
            row_sources = view_checks(root, stage, "rows.c", ROWS_TYPES, ROWS_CHECKS)
            slot_sources = view_checks(root, stage, "slots.c", SLOTS_TYPES)
            collision_sources = view_checks(root, stage, "collision.c", COLLISION_TYPES, COLLISION_CHECK)
            pointer = (root / "pointer.c").read_text(encoding="utf-8")
            if "typedef struct PointerViews " not in pointer or "struct PointerViews {" in pointer:
                raise SystemExit(f"{stage} must keep the pointer-only C record incomplete")
            for cc in compilers:
                exe = root / f"check-{cc}.exe"
                flags = ["-std=c11", "-O2", "-fno-strict-aliasing", "-pedantic-errors",
                         "-Werror=incompatible-pointer-types"]
                macros = run([cc, "-dM", "-E", "-x", "c", "-"], root, settings, source="")
                if "#define __GNUC__ " in macros and "#define __clang__ " not in macros:
                    flags += ["-flto", "-Werror=lto-type-mismatch"]
                run([cc, *flags, "checked.c", "companion.c", "-o", exe], root, settings)
                run([exe], root, settings)
                print(f"PASS {stage} {cc} C record slice field types and by-value callback round trip")
                run([cc, *flags, "pointer.c", "pointer_companion.c", "-o", exe], root, settings)
                run([exe], root, settings)
                print(f"PASS {stage} {cc} pointer-only record with view fields")
                for source in collision_sources:
                    run([cc, *flags, "-fsyntax-only", source], root, settings)
                print(f"PASS {stage} {cc} private slice qualifiers, callback and descriptor pointers")
                for source in row_sources:
                    run([cc, *flags, source, "rows_companion.c", "-o", exe], root, settings)
                    run([exe], root, settings)
                    print(f"PASS {stage} {cc} {source} mutable and read-only record slices")
                for source in slot_sources:
                    run([cc, *flags, source, "slots_companion.c", "-o", exe], root, settings)
                    run([exe], root, settings)
                    print(f"PASS {stage} {cc} {source} descriptor addresses and qualifiers")


if __name__ == "__main__":
    main()
