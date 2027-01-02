#!/usr/bin/env python3
"""Infer recursive and optional branch results without losing established context."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RECURSIVE_IF = """enum Result: More(*Result), Done

probe(k uint):
 if k == 0:
  match probe(1):
   .More(next): *next
   _: none ?? Result.Done
 else: none ?? Result.Done

main() uint:
 match probe(0):
  .Done: 0
  _: 1
"""
RECURSIVE_MATCH = """enum Result: More(*Result), Done

probe(k uint):
 match k:
  0:
   match probe(1):
    .More(next): *next
    _: none ?? Result.Done
  _: none ?? Result.Done

main() uint:
 match probe(0):
  .Done: 0
  _: 1
"""
KNOWN_HINTS = """import tags

pick_byte(k uint) byte:
 match k:
  0: return 8
  1: none ?? 255
  _: 7

pick_tag(k uint) tags.Tag:
 match k:
  0: return tags.Tag.One
  1: .Two
  _: .One

pick_float(k uint, b f32):
 match k:
  0: 2
  1: b
  _: 3

main() uint:
 if pick_byte(1) != 255 || pick_tag(1) != tags.Tag.Two: return 1
 if sizeof(pick_float(0, 0.5)) != sizeof(f32) || pick_float(1, 0.5) != 0.5: return 2
 0
"""
UNKNOWN = """probe(k uint):
 match k:
  0: missing
  1: .{n=1}
  _: 7
"""
FALLTHROUGH = """nop() {}
probe(k uint) uint:
 n = match k:
  0: nop()
  1: return 1
  _: 7
 n
"""
VOID_ARMS = (
    ("if_first", " n=if b:\n  nop()\n else: 7", (4, 3)),
    ("if_last", " n=if b: value else:\n  nop()", (4, 3)),
    ("match_last", " n=match b {\n  true: 7,\n  false: nop()\n }", (5, 10)),
)
OPTIONAL_RECORD = """struct Box<T>: item T

pick_if(flag bool):
 site = if flag:
  marker = 7
  Box<uint>{marker}
 else: none
 site

pick_match(k uint):
 site = match k:
  0: return Box<uint>{9}
  1: none
  _: Box<uint>{7}
 site

pick_nested(k uint):
 site = if k == 0:
  assert(k == 0)
  none
 else: (if k == 1: Box<uint>{9} else: none)
 site

pick_exiting(flag bool):
 site = if flag: Box<uint>{7} else:
  return Box<uint>{9}
  none
 site

main():
 assert(pick_if(false) == none)
 assert((pick_if(true) ?? Box<uint>{0}).item == 7)
 assert((pick_match(0) ?? Box<uint>{0}).item == 9)
 assert(pick_match(1) == none)
 assert((pick_match(2) ?? Box<uint>{0}).item == 7)
 assert(pick_nested(0) == none && pick_nested(2) == none)
 assert((pick_nested(1) ?? Box<uint>{0}).item == 9)
 assert(pick_exiting(true).item == 7 && pick_exiting(false).item == 9)
"""
OPTIONAL_NESTED = """mut closed uint = 0
struct Box: bytes byte[96], digit uint
Box.close() uses state: closed = 10*closed + digit
make() Box:
 bytes byte[96]
 bytes[95] = 149
 Box{bytes digit=7}

pick(k uint) uses state:
 local = make()
 payload ?Box = none
 nested ? ?Box = payload
 site = if k == 0: local elif k == 1: none else: nested
 if inner = site:
  if item = inner:
   assert(item.bytes[95] == 149)
   return item.digit
  return 2
 0

already_optional(k uint):
 payload ?uint = none
 nested ? ?uint = payload
 if k == 0: payload elif k == 1: none else: nested

main() uses state:
 assert(pick(0) == 7 && closed == 7)
 closed = 0
 assert(pick(1) == 0 && closed == 7)
 closed = 0
 assert(pick(2) == 2 && closed == 7)
 assert(already_optional(1) == none)
 if inner = already_optional(0): assert(inner == none)
 else: assert(false)
 if inner = already_optional(2): assert(inner == none)
 else: assert(false)
"""
NESTED_NONE = """struct Parcel: label str, count uint

first(x,y bool):
 site = if x:
  trust:
   if y: none else: none
 else: Parcel{"live", 7}
 site

last(k uint):
 site = match k:
  0: Parcel{"live", 7}
  _: (if k == 1: (trust { none }) else: (match k {2: none, _: none}))
 site

early(k uint):
 site = if k == 0: Parcel{"head", 9} else:
  match k:
   1: return Parcel{"exit", 4}
   _: none
 site

main():
 assert(first(true, true) == none && first(true, false) == none)
 assert((first(false, true) ?? Parcel{"", 0}).label == "live")
 assert((last(0) ?? Parcel{"", 0}).count == 7)
 assert(last(1) == none && last(2) == none && last(3) == none)
 assert((early(0) ?? Parcel{"", 0}).label == "head")
 assert((early(1) ?? Parcel{"", 0}).count == 4 && early(2) == none)
"""
OPTIONAL_PEERS = """iface Meter: value() uint
struct Box: n uint
Box.value() uint: n
pick(x Meter, k uint) uint:
 v = if k == 0: x else: (if k == 1: none else: x)
 if inner = v: return inner.value()
 0

partial(k uint) uint:
 n = 7
 v = if k == 0: &n else: (match k {1: &n, 2: none})
 if p = v: return *p
 0

pick_signed(k uint, signed int):
 if k == 0: 7 as byte elif k == 1: none else: signed

old_unsigned(k uint):
 if k == 0: 7 as byte elif k == 1: none else: 300

old_exiting_if(flag bool) uint:
 site = if flag:
  return 9
  none
 else: 7
 site ?? 0

old_exiting_match(k uint) uint:
 site = match k:
  0:
   return 9
   none
  _: 7
 site ?? 0

main():
 b = Box{7}
 assert(pick(&b, 0) == 7 && pick(&b, 1) == 0 && pick(&b, 2) == 7)
 assert(partial(0) == 7 && partial(1) == 7 && partial(2) == 0 && partial(3) == 0)
 assert((pick_signed(0, -7) ?? 0) == 7)
 assert(pick_signed(1, -7) == none)
 assert((pick_signed(2, -7) ?? 0) == -7)
 assert((old_unsigned(2) ?? 0) == 300)
 assert(old_exiting_if(true) == 9 && old_exiting_if(false) == 7)
 assert(old_exiting_match(0) == 9 && old_exiting_match(1) == 7)
"""
MISMATCHED_OPTIONAL = """struct Box: n uint
pick(k uint, number ?uint):
 site = if k == 0: Box{7} elif k == 1: none else: number
 site
"""


def run(exe: Path, source: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), *args, source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )


def check_void_arm(exe: Path, project: Path, name: str, text: str, site: tuple[int, int]) -> None:
    source = project / f"{name}.qq"
    source.write_text(text, encoding="utf-8")
    proc = run(exe, source, "check", "--json")
    assert proc.returncode == 1 and not proc.stderr, (exe, name, proc)
    payload = json.loads(proc.stdout)
    assert payload == {"ok": False, "errors": [{
        "level": "error", "code": "E116", "file": source.name, "line": site[0], "col": site[1],
        "msg": "incompatible branch types: expected 'uint', got 'void'",
    }]}, (exe, name, payload)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-branch-peer-") as raw:
        project = Path(raw)
        (project / "tags.qq").write_text("pub enum Tag: One, Two\n", encoding="utf-8")
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for name, text in (("recursive_if", RECURSIVE_IF), ("recursive_match", RECURSIVE_MATCH),
                               ("known_hints", KNOWN_HINTS), ("optional_record", OPTIONAL_RECORD),
                               ("optional_nested", OPTIONAL_NESTED), ("optional_peers", OPTIONAL_PEERS),
                               ("nested_none", NESTED_NONE)):
                source = project / f"{name}.qq"
                source.write_text(text, encoding="utf-8")
                for target in ("interp", "native"):
                    proc = run(exe, source, "run", "-t", target)
                    assert proc.returncode == 0, (exe, name, target, proc)

            check_void_arm(exe, project, "fallthrough", FALLTHROUGH, (4, 6))
            for name, body, site in VOID_ARMS:
                check_void_arm(exe, project, name, f"nop() {{}}\nprobe(b bool, value uint) uint:\n{body}\n n\n", site)

            for name, text, expected in (("unknown", UNKNOWN, [("E108", 3)]),
                                         ("mismatched_optional", MISMATCHED_OPTIONAL, [("E116", 3)])):
                source = project / f"{name}.qq"
                source.write_text(text, encoding="utf-8")
                proc = run(exe, source, "check", "--json")
                assert proc.returncode == 1 and proc.stdout, (exe, name, proc)
                row = json.loads(proc.stdout)
                actual = [(e["code"], e["line"]) for e in row["errors"]]
                assert not row["ok"] and actual == expected, (exe, name, row)
                if name == "mismatched_optional":
                    error, = row["errors"]
                    assert error == {
                        "level": "error", "code": "E116", "file": source.name, "line": 3, "col": 51,
                        "msg": "type mismatch: expected 'Box', got '?uint'",
                    }, (exe, error)
    print("PASS recursive and optional branch inference in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
