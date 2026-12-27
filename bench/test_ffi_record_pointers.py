#!/usr/bin/env python3
"""Check C type identity for pointers in extern declarations and callbacks."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from seed_fixture import seed_copy


ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """\
struct Packet: value int, next const *Packet, visit fn(const *Packet) int
struct Context: packet const *const *Packet, factor const *i32
struct BridgePoint: value i32

extern wire_apply(cb fn(const *BridgePoint) i32) i32 uses mem
extern wire_slot() const *const *BridgePoint
extern qqffi_packet() Packet
extern qqffi_identity(p const *Packet) const *Packet
extern qqffi_probe(p Packet, c Context) int
extern qqffi_slot() const *const *Packet
extern qqffi_slot_identity(p const *const *Packet) const *const *Packet
extern qqffi_apply_slot(p const *const *Packet, cb fn(const *const *Packet) const *const *Packet) const *const *Packet
extern qqffi_slot_callback() fn(const *const *Packet) const *const *Packet
extern qqffi_writable_slot() **Packet
extern qqffi_writable_identity(p **Packet) **Packet
extern qqffi_inner_const(p *(const *Packet)) *(const *Packet)
extern qqffi_outer_const(p const **Packet) const **Packet

extern scalar_inner() *(const *bool)
extern scalar_outer() const **bool
extern scalar_apply_inner(p *(const *bool), cb fn(*(const *bool)) *(const *bool)) *(const *bool)
extern scalar_apply_outer(p const **bool, cb fn(const **bool) const **bool) const **bool
extern scalar_c_inner() fn(*(const *bool)) *(const *bool)
extern scalar_c_outer() fn(const **bool) const **bool
extern fn_slot() const *fn(const *bool) bool
extern fn_slot_apply(slot const *fn(const *bool) bool, cb fn(const *fn(const *bool) bool) const *fn(const *bool) bool) const *fn(const *bool) bool
extern fn_slot_cb() fn(const *fn(const *bool) bool) const *fn(const *bool) bool
extern flag_value(yes bool) const *bool
extern raw_slot() const **void
extern raw_identity(slot const **void) const **void
extern unsigned_byte_relay(p const *byte, cb fn(const *byte) byte) byte

read_point(point const *BridgePoint) i32: point.value
visit(p const *Packet) int: 2*p.value
visit_slot(p const *const *Packet) const *const *Packet: p
pass_inner(p *(const *bool)) *(const *bool): p
pass_outer(p const **bool) const **bool: p
pass_byte(p const *byte) byte: *p
pass_slot(slot const *fn(const *bool) bool) const *fn(const *bool) bool: slot

scalar_pointers() int uses mem:
 pi=scalar_inner()
 if scalar_apply_inner(pi,pass_inner)!=pi||scalar_c_inner()(pi)!=pi: return 9
 po=scalar_outer()
 if scalar_apply_outer(po,pass_outer)!=po||scalar_c_outer()(po)!=po: return 10
 slot=fn_slot()
 if fn_slot_apply(slot,pass_slot)!=slot||fn_slot_cb()(slot)!=slot: return 11
 f=*slot
 if f(flag_value(false))||!f(flag_value(true)): return 12
 raw=raw_slot()
 if raw_identity(raw)!=raw: return 13
 b byte=234
 if unsigned_byte_relay(&b,pass_byte)!=234: return 14
 0

main() int uses mem:
 seed=qqffi_packet()
 p=Packet{value=7, next=seed.next, visit=visit}
 ref const *Packet=&p
 if qqffi_identity(ref)!=ref: return 2
 factor i32=2
 if qqffi_probe(p, Context{packet=&ref,factor=&factor})!=36: return 1
 slot=qqffi_slot()
 if qqffi_slot_identity(slot)!=slot: return 3
 if qqffi_apply_slot(slot,visit_slot)!=slot: return 4
 callback=qqffi_slot_callback()
 if callback(slot)!=slot: return 5
 writable=qqffi_writable_slot()
 if qqffi_writable_identity(writable)!=writable: return 6
 if qqffi_inner_const(0 as *(const *Packet))==0 as *(const *Packet): return 7
 if qqffi_outer_const(writable)!=writable: return 8
 if wire_apply(read_point)!=41: return 15
 point=wire_slot()
 if read_point(*point)!=41: return 16
 scalar_pointers()
"""

CHECKED = """\
#include "program.c"
#include <stdbool.h>
struct BridgePoint { int32_t value; };
typedef const struct Packet *const *(*slot_fn)(const struct Packet *const *);
typedef const bool **(*inner_cb)(const bool **);
typedef bool *const *(*outer_cb)(bool *const *);
typedef bool (*flag_cb)(const bool *);
typedef flag_cb const *(*flag_slot_cb)(flag_cb const *);
typedef uint8_t (*byte_cb)(const uint8_t *);
_Static_assert(_Generic(((struct Packet *)0)->next, const struct Packet *: 1, default: 0),
               "Packet.next pointee type");
_Static_assert(_Generic(((struct Packet *)0)->visit, int64_t (*)(const struct Packet *): 1, default: 0),
               "Packet.visit parameter type");
_Static_assert(_Generic(((struct Context *)0)->packet, const struct Packet *const *: 1, default: 0),
               "Context.packet pointee type and qualifiers");
_Static_assert(_Generic(((struct Context *)0)->factor, const int32_t *: 1, default: 0),
               "Context.factor pointee type");
"""

COMPANION = """\
#include <stdbool.h>
#include <stdint.h>

struct Packet {
    int64_t value;
    const struct Packet *next;
    int64_t (*visit)(const struct Packet *);
};

struct Context { const struct Packet *const *packet; const int32_t *factor; };
struct BridgePoint { int32_t value; };

static const struct BridgePoint bridge_point = {41};
static const struct BridgePoint *const bridge_slot = &bridge_point;
int32_t wire_apply(int32_t (*callback)(const struct BridgePoint *)) { return callback(&bridge_point); }
const struct BridgePoint *const *wire_slot(void) { return &bridge_slot; }
typedef const struct Packet *const *(*slot_fn)(const struct Packet *const *);

static int64_t read_packet(const struct Packet *p) { return p->value; }
static const struct Packet tail = {11, &tail, read_packet};
static const struct Packet *const tail_slot = &tail;
static const struct Packet *inner_const_slot = &tail;
static struct Packet head = {7, &tail, read_packet};
static struct Packet *head_slot = &head;

struct Packet qqffi_packet(void) { return tail; }
const struct Packet *qqffi_identity(const struct Packet *p) { return p; }
const struct Packet *const *qqffi_slot(void) { return &tail_slot; }
const struct Packet *const *qqffi_slot_identity(const struct Packet *const *p) {
    return *p == &tail ? p : 0;
}
const struct Packet *const *qqffi_apply_slot(const struct Packet *const *p, slot_fn cb) {
    return cb(p);
}
slot_fn qqffi_slot_callback(void) { return qqffi_slot_identity; }
struct Packet **qqffi_writable_slot(void) { return &head_slot; }
struct Packet **qqffi_writable_identity(struct Packet **p) { return *p == &head ? p : 0; }
const struct Packet **qqffi_inner_const(const struct Packet **p) { return p ? p : &inner_const_slot; }
struct Packet *const *qqffi_outer_const(struct Packet *const *p) { return *p == &head ? p : 0; }

int64_t qqffi_probe(struct Packet p, struct Context c) {
    const struct Packet *original = *c.packet;
    if (p.next != &tail || original->next != &tail || original->value != p.value || *c.factor != 2)
        return 0;
    return p.visit(p.next) + p.visit(original);
}

typedef const bool **(*inner_cb)(const bool **);
typedef bool *const *(*outer_cb)(bool *const *);
typedef bool (*flag_cb)(const bool *);
typedef flag_cb const *(*flag_slot_cb)(flag_cb const *);
typedef uint8_t (*byte_cb)(const uint8_t *);

static bool yes = true;
static const bool no = false;
static const bool *inner = &yes;
static bool *outer = &yes;
static void *raw = &yes;

static const bool **read_inner(const bool **p) { return **p ? p : 0; }
static bool *const *read_outer(bool *const *p) { return **p ? p : 0; }
static bool read_flag(const bool *p) { return *p; }
static flag_cb const *read_flag_slot(flag_cb const *p) { return p; }
static flag_cb flag = read_flag;

const bool **scalar_inner(void) { return &inner; }
bool *const *scalar_outer(void) { return &outer; }
inner_cb scalar_c_inner(void) { return read_inner; }
outer_cb scalar_c_outer(void) { return read_outer; }
const bool **scalar_apply_inner(const bool **p, inner_cb cb) { return cb(p); }
bool *const *scalar_apply_outer(bool *const *p, outer_cb cb) { return cb(p); }
flag_cb const *fn_slot(void) { return &flag; }
flag_cb const *fn_slot_apply(flag_cb const *slot, flag_slot_cb cb) { return cb(slot); }
flag_slot_cb fn_slot_cb(void) { return read_flag_slot; }
const bool *flag_value(bool value) { return value ? &yes : &no; }
void *const *raw_slot(void) { return &raw; }
void *const *raw_identity(void *const *slot) { return *slot == &yes ? slot : 0; }
uint8_t unsigned_byte_relay(const uint8_t *p, byte_cb cb) { return cb(p); }
"""

SYMBOL_TYPES = {
    "wire_apply": "int32_t (*)(int32_t (*)(const struct BridgePoint *))",
    "wire_slot": "const struct BridgePoint *const *(*)(void)",
    "qqffi_identity": "const struct Packet *(*)(const struct Packet *)",
    "qqffi_slot": "const struct Packet *const *(*)(void)",
    "qqffi_slot_identity": "slot_fn",
    "qqffi_apply_slot": "const struct Packet *const *(*)(const struct Packet *const *, slot_fn)",
    "qqffi_slot_callback": "slot_fn (*)(void)",
    "qqffi_writable_slot": "struct Packet **(*)(void)",
    "qqffi_writable_identity": "struct Packet **(*)(struct Packet **)",
    "qqffi_inner_const": "const struct Packet **(*)(const struct Packet **)",
    "qqffi_outer_const": "struct Packet *const *(*)(struct Packet *const *)",
    "scalar_inner": "const bool **(*)(void)",
    "scalar_outer": "bool *const *(*)(void)",
    "scalar_apply_inner": "const bool **(*)(const bool **, inner_cb)",
    "scalar_apply_outer": "bool *const *(*)(bool *const *, outer_cb)",
    "scalar_c_inner": "inner_cb (*)(void)",
    "scalar_c_outer": "outer_cb (*)(void)",
    "fn_slot": "flag_cb const *(*)(void)",
    "fn_slot_apply": "flag_cb const *(*)(flag_cb const *, flag_slot_cb)",
    "fn_slot_cb": "flag_slot_cb (*)(void)",
    "flag_value": "const bool *(*)(bool)",
    "raw_slot": "void *const *(*)(void)",
    "raw_identity": "void *const *(*)(void *const *)",
    "unsigned_byte_relay": "uint8_t (*)(const uint8_t *, byte_cb)",
}


def c_aliases(generated):
    return {
        symbol: alias for alias, symbol in re.findall(
            r'\b((?:qqx_|qq_ext)\d+)\([^\n;]*\)\s+QQ_SYM\("([^"]+)"\);',
            generated.read_text(encoding="utf-8"),
        )
    }


def check_source(generated):
    aliases = c_aliases(generated)
    return (
        CHECKED
        + "".join(
            f'_Static_assert(__builtin_types_compatible_p(__typeof__(&{aliases[symbol]}), '
            f'{typ}), "{symbol} exact C type");\n'
            for symbol, typ in SYMBOL_TYPES.items()
        )
    )


def run(label, command, settings=None):
    result = subprocess.run(command, env=settings, capture_output=True, text=True, timeout=30)
    if result.returncode:
        print(f"FAIL {label} (exit {result.returncode})", file=sys.stderr)
        print(result.stdout + result.stderr, end="", file=sys.stderr)
    return result.returncode == 0


def check_pointer_only(compiler, directory, settings):
    src, generated = (directory / name for name in ("pointer_only.qq", "pointer_only.c"))
    src.write_text("""\
struct ForwardPoint: value i32
struct UnusedPoint: unused_payload int
extern wire_point(cb fn(const *ForwardPoint) i32) i32 uses mem
read_point(p const *ForwardPoint) i32: p.value
main() i32 uses mem: wire_point(read_point)
""", encoding="utf-8")
    if not run("emit a pointer-only record", [compiler, "build", "-t", "c11", "-o", generated, src], settings):
        return False
    c = generated.read_text(encoding="utf-8")
    if "typedef struct ForwardPoint " not in c or "struct ForwardPoint {" in c or "qqm_unused_payload" in c:
        print("FAIL pointer-only records need just a public forward declaration and the used private types")
        return False
    print("PASS pointer-only record forwarding and private type reachability")
    return True


def check_collision(compiler, compilers, directory, settings):
    src, generated, checked = (directory / name for name in ("collision.qq", "collision.c", "check_collision.c"))
    (directory / "foreign.qq").write_text("""\
extern struct OwnedOpaque
extern struct NestedTag
pub struct OwnedValue: value i32
pub struct SharedName: value f64
""", encoding="utf-8")
    src.write_text("""\
import foreign
struct OwnedOpaque: value i32
struct OwnedValue: value i32
struct SharedName: value i32
struct Carrier: embedded const *foreign.NestedTag
struct NestedTag: value i32
extern keep_opaque(p const *foreign.OwnedOpaque) i32
extern keep_value(v foreign.OwnedValue) i32
extern keep_carrier(p const *Carrier) i32
extern probe_opaque(cb fn(const *OwnedOpaque) i32) i32 uses mem
extern probe_value(cb fn(const *OwnedValue) i32) i32 uses mem
extern probe_nested(cb fn(const *NestedTag) i32) i32 uses mem
extern probe_local(p const *SharedName) i32
extern probe_foreign(p const *foreign.SharedName) i32
read_opaque(p const *OwnedOpaque) i32: p.value
read_value(p const *OwnedValue) i32: p.value
read_nested(p const *NestedTag) i32: p.value
main() i32 uses mem:
 old_tags=keep_opaque(0 as *foreign.OwnedOpaque) + keep_value(foreign.OwnedValue{value=0})
 clashes=probe_local(0 as *SharedName) + probe_foreign(0 as *foreign.SharedName)
 nested=keep_carrier(0 as *Carrier) + probe_nested(read_nested)
 old_tags + probe_opaque(read_opaque) + probe_value(read_value) + clashes + nested
""", encoding="utf-8")
    if not run("emit colliding record tags", [compiler, "build", "-t", "c11", "-o", generated, src], settings):
        return False
    aliases = c_aliases(generated)
    checks = ('#include "collision.c"\nstruct SharedName;\nstruct Carrier;\nstruct NestedTag;\n'
              '_Static_assert(__builtin_types_compatible_p(__typeof__(&{keep_opaque}), '
              'int32_t (*)(const struct OwnedOpaque *)), "keep opaque tag");\n'
              '_Static_assert(__builtin_types_compatible_p(__typeof__(&{keep_value}), '
              'int32_t (*)(struct OwnedValue)), "keep by-value tag");\n'
              '_Static_assert(!__builtin_types_compatible_p(__typeof__(&{probe_opaque}), '
              'int32_t (*)(int32_t (*)(const struct OwnedOpaque *))), "opaque tag is reserved");\n'
              '_Static_assert(!__builtin_types_compatible_p(__typeof__(&{probe_value}), '
              'int32_t (*)(int32_t (*)(const struct OwnedValue *))), "by-value tag is reserved");\n'
              '_Static_assert(__builtin_types_compatible_p(__typeof__(&{keep_carrier}), '
              'int32_t (*)(const struct Carrier *)), "keep forward carrier tag");\n'
              '_Static_assert(!__builtin_types_compatible_p(__typeof__(&{probe_nested}), '
              'int32_t (*)(int32_t (*)(const struct NestedTag *))), "nested opaque tag is reserved");\n'
              '_Static_assert(!__builtin_types_compatible_p(__typeof__(&{probe_local}), '
              'int32_t (*)(const struct SharedName *)), "local pointer tag is ambiguous");\n'
              '_Static_assert(!__builtin_types_compatible_p(__typeof__(&{probe_foreign}), '
              'int32_t (*)(const struct SharedName *)), "imported pointer tag is ambiguous");\n')
    checked.write_text(checks.format(**aliases), encoding="utf-8")
    results = [run(f"{cc} colliding record tags", [cc, "-std=c11", "-pedantic-errors", "-fsyntax-only", checked])
               for cc in compilers]
    return all(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--seed", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    compilers = [cc for cc in ("gcc", "clang") if shutil.which(cc)]
    if not compilers:
        parser.error("GCC or Clang is required")

    ok = True
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-ffi-record-pointers-") as temp:
        root = Path(temp)
        seed = seed_copy(root, args.seed.resolve())
        for stage, compiler in (("selfhost", args.qq.resolve()), ("stage0", seed)):
            directory = root / stage
            directory.mkdir()
            src, generated = directory / "program.qq", directory / "program.c"
            checked, companion = directory / "checked.c", directory / "companion.c"
            src.write_text(PROGRAM, encoding="utf-8")
            companion.write_text(COMPANION, encoding="utf-8")
            if not run(f"{stage} emits C11", [compiler, "build", "-t", "c11", "-o", generated, src], settings):
                ok = False
                continue
            checked.write_text(check_source(generated), encoding="utf-8")
            for cc in compilers:
                exe = directory / f"check-{cc}"
                flags = ["-std=c11", "-O2", "-fno-lto", "-fno-strict-aliasing",
                         "-pedantic-errors", "-Werror=incompatible-pointer-types"]
                label = f"{stage} {cc}"
                built = run(f"{label} compile and link", [cc, *flags, checked, companion, "-o", exe])
                if built and run(f"{label} runtime", [exe]):
                    print(f"PASS {label} C record and scalar pointer types")
                else:
                    ok = False
            if not check_collision(compiler, compilers, directory, settings):
                ok = False
            if stage == "selfhost" and not check_pointer_only(compiler, directory, settings):
                ok = False
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
