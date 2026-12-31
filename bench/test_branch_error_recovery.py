#!/usr/bin/env python3
"""Check which branch supplies a value and where its type error belongs."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STATE = """import std/owned_map

pub struct State:
 table owned_map.OwnedStrMap<uint>
"""
MAIN = """import state
import std/owned_map

_optional(s *state.State) uint:
 n = s.table.get("key") else:
  return 9
 n

_match(s *state.State, b bool) uint:
 n = match b:
  true: s.table.get("key")
  false: return 8
 n ?? 11

main() uint uses alloc:
 use s = state.State{table=owned_map.new<uint>()}
 if _optional(&s) != 9 || _match(&s, true) != 11 || _match(&s, false) != 8: return 1
 s.table.set("key", 23)
 if _optional(&s) != 23 || _match(&s, true) != 23: return 2
 0
"""
VOID = """nop() {}
probe(b bool) uint:
 n = if b { nop() } else { return 1 }
 0
"""
# This cycle settles in Stage 0 after the last arm supplies its type.
STAGE0_CYCLE = """probe(k uint):
 match k:
  0: factory()()
  1: return probe(2)
  _: none ?? 11

factory(): leaf

leaf(): probe(2)

main() uint:
 if probe(2) != 11: return 1
 0
"""
# Only live branches must supply a value. Mark the expected payload at each error.
REQUIRED = """struct Card: n uint
read() Card!bad(uint): fail bad(7)
iface Tagged: tag() uint
Card.tag() uint: n
take(c Card) Card: c
if_first(b bool) Card: if b { none } else { Card{7} } // expect Card
if_last(b bool) Card: if b { Card{7} } else { none } // expect Card
middle(k uint) Card:
 if k==0 { return Card{9} } elif k==1 { none } else { Card{7} } // expect Card
match_first(k uint) Card: match k {0: none, _: Card{7}} // expect Card
match_last(k uint) Card: match k {0: Card{7}, _: none} // expect Card
mixed(b bool) Card:
 if b {
  return Card{9}
  none // unreachable
 } else { none } // expect Card
catch_first() ?Card:
 read() catch {bad(code): match code {0: none, _: Card{code}}} // expect Card
catch_last() ?Card:
 read() catch {bad(code): match code {0: Card{code}, _: none}} // expect Card
nested(a,b bool) Card: take(if a: (if b: Card{7} else: none) else: Card{8}) // expect Card
as_iface(b bool,p *Card) Tagged: if b { none } else { p } // expect Tagged
as_fallback(b bool,n ?uint) ?uint: n ?? (if b: none else: 17) // expect uint
as_scalar(b bool) uint: if b: none else: 17 // expect uint
wrapped(b bool) Card: if b { trust { none } } else { Card{7} } // expect Card
"""
OPTIONAL = """struct Card: n uint
struct Box<T>: value T
empty<T>() Box<T>: Box<T>{}
iface Tagged: tag() uint
Card.tag() uint: n
wrapped(b bool) ?Card: none ?? match b {true: trust {none}, false: Card{7}}
from_call(b bool) ?Box<byte>: none ?? (if b: none else: empty())
from_match(b bool) ?byte: none ?? match b {true: none, false: 17}
from_iface(a,b bool,p *Card) ?Tagged: none ?? (if a: (if b: none else: p) else: p)
unwrap(b bool) ?byte:
 n byte=(match b {true: none, false: 17})?
 n
exits(k uint) Card:
 match k:
  0:
   return Card{9}
   none
  _: Card{7}
inferred(k uint): match k {0: none, _: Card{7}}

main() uint:
 if from_call(true) != none || (from_call(false) ?? return 1).value != 0: return 2
 if from_match(true) != none || from_match(false) != 17: return 3
 item=Card{23}
 if from_iface(true,true,&item) != none: return 4
 found=from_iface(true,false,&item) ?? return 5
 if found.tag() != 23: return 6
 if unwrap(true) != none || unwrap(false) != 17: return 7
 if exits(0).n != 9 || exits(1).n != 7: return 8
 if inferred(0) != none || (inferred(1) ?? return 9).n != 7: return 10
 if wrapped(true) != none || (wrapped(false) ?? return 11).n != 7: return 12
 _=if exits(1).n==7 { match exits(0).n {0: none, _: Card{7}} } else { Card{7} }
 0
"""
PARTIAL = """struct Card: n uint
probe(b bool) Card:
 if b: none
"""


def run(exe: Path, source: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), *args, source.name],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )


def errors(exe: Path, source: Path) -> list[dict]:
    proc = run(exe, source, "check", "--json")
    if proc.returncode != 1 or not proc.stdout:
        raise AssertionError((exe, source.name, proc))
    row = json.loads(proc.stdout)
    if row.get("ok") is not False or not row["errors"]:
        raise AssertionError((exe, row))
    return row["errors"]


def interpret(exe: Path, source: Path) -> None:
    proc = run(exe, source, "run", "-t", "interp")
    if proc.returncode != 0:
        raise AssertionError((exe, source.name, proc))


def check_none(exe: Path, source: Path) -> None:
    source.write_text(REQUIRED, encoding="utf-8")
    want = []
    for line, text in enumerate(REQUIRED.splitlines(), 1):
        code, marker, ty = text.partition(" // expect ")
        if marker:
            want.append(("E116", line, code.index("none") + 1, f"type mismatch: expected '{ty}', got 'none'"))
    got = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors(exe, source)]
    if got != want:
        raise AssertionError((exe, got, want))

    source.write_text(OPTIONAL, encoding="utf-8")
    interpret(exe, source)

    source.write_text(PARTIAL, encoding="utf-8")
    rows = errors(exe, source)
    if len(rows) != 1 or rows[0]["code"] != "E116" or "must return a value on all paths" not in rows[0]["msg"]:
        raise AssertionError((exe, rows))


def check(exe: Path, source: Path, expected: list[tuple[str, str, int]]) -> None:
    rows = errors(exe, source)
    detail = "unknown generic type 'OwnedStrMap'" if expected[0][0] == "E102" else "expression must produce a value"
    if [(e["code"], Path(e["file"]).name, e["line"]) for e in rows] != expected or detail not in rows[0]["msg"]:
        raise AssertionError((exe, source.name, rows, expected))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    for exe in (args.qqc.resolve(), args.qq.resolve()):
        with tempfile.TemporaryDirectory(prefix="qq-branch-error-") as raw:
            root = Path(raw)
            state = root / "state.qq"
            source = root / "main.qq"
            source.write_text(MAIN, encoding="utf-8")
            state.write_text(STATE, encoding="utf-8")
            interpret(exe, source)

            state.write_text(STATE.replace("owned_map.OwnedStrMap", "OwnedStrMap"), encoding="utf-8")
            check(exe, source, [("E102", "state.qq", 4)])

            source.write_text(VOID, encoding="utf-8")
            check(exe, source, [("E116", "main.qq", 3)])

            check_none(exe, source)

            if exe == args.qqc.resolve():
                source.write_text(STAGE0_CYCLE, encoding="utf-8")
                interpret(exe, source)
    print("PASS branch error recovery in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
