#!/usr/bin/env python3
"""Check the active defer reported for a rejected manual close."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_diag_timeline import CLEANUP, CONFLICT, NAME, ROOT, events, run

HEADER = """struct Hold: n uint
Hold.close() uses io: print_u(n)
struct Pair: item Hold
struct Duo: left,right Hold
Duo.close() uses io { left.close(); right.close() }
probe(flag bool) uses io:
"""

REFS = """struct Refs: p,q *Hold
Refs.close() uses io { p.close(); q.close() }
"""

CASES = (
    (
        "two pending closes of one field",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.left.close()\n x.left.close()\n",
        (10, 2), None, "x.left",
    ),
    (
        "only the older field close is still pending",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.left.close()\n",
        (9, 8), (8, 2), "x.left",
    ),
    (
        "an earlier sibling pointer pins the binding without closing it",
        " a=Hold{1}; b=Hold{2}\n x=Refs{&a,&b}\n defer x.p.close()\n defer x.q.close()\n x.q.close()\n",
        (11, 2), (10, 2), "x.q",
    ),
    (
        "a later sibling pointer is independent",
        " a=Hold{1}; b=Hold{2}\n x=Refs{&a,&b}\n defer x.q.close()\n defer x.p.close()\n x.q.close()\n",
        (11, 2), (9, 2), "x.q",
    ),
    (
        "a whole close after a pin still overlaps",
        " a=Hold{1}; b=Hold{2}\n x=Refs{&a,&b}\n defer x.p.close()\n defer x.close()\n defer x.q.close()\n x.q.close()\n",
        (12, 2), None, "x.q",
    ),
    (
        "a whole value and its field are closed by one defer",
        " x=Duo{Hold{1},Hold{2}}\n defer { x.close(); x.left.close() }\n x.left.close()\n",
        (9, 2), (8, 2), "x.left",
    ),
    (
        "a separate whole cleanup precedes the field cleanup",
        " x=Duo{Hold{1},Hold{2}}\n defer x.close()\n defer x.left.close()\n x.left.close()\n",
        (10, 2), None, "x.left",
    ),
    (
        "a separate whole cleanup follows the field cleanup",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.close()\n x.left.close()\n",
        (10, 2), None, "x.left",
    ),
    (
        "whole local through an alias",
        " x=Hold{1}\n defer x.close()\n p=&x\n p.close()\n",
        (10, 2), (8, 2), "x",
    ),
    (
        "projected place through an alias in a nested defer",
        " x=Pair{Hold{1}}\n p=&x.item\n defer x.item.close()\n defer { defer p.close() }\n",
        (10, 16), (9, 2), "x.item",
    ),
    (
        "possible owner replacement before scheduling",
        " x=Hold{1}\n if flag: x=Hold{2}\n defer x.close()\n x.close()\n",
        (10, 2), (9, 2), "x",
    ),
    (
        "several fields share a registration in a detached frame",
        " x=Duo{Hold{1},Hold{2}}\n defer { x.left.close(); x.right.close() }\n defer { defer x.close() }\n",
        (9, 16), (8, 2), "x",
    ),
    (
        "early return retires an inner registration",
        " x=Hold{1}\n"
        " defer:\n"
        "  x=Hold{2}\n"
        "  p *Hold=&x\n"
        "  defer p.close()\n"
        "  defer p.close()\n"
        " if flag:\n"
        "  defer x.close()\n"
        "  return\n",
        (12, 9), (11, 3), "x",
    ),
    (
        "two registrations overlap the manual close",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.right.close()\n x.close()\n",
        (10, 2), None, "x",
    ),
)


def require(ok, *details):
    if not ok:
        raise AssertionError(details)


def prior_close(binary, wd):
    # The read can follow the close on an earlier iteration. The first owner is gone.
    (wd / NAME).write_text("""import std/str
probe(flag bool) uses alloc:
 data=str.buf_from("first")
 data.close()
 data=str.buf_from("next")
 for i..2:
  _=data.len
  if flag: data.close()
""", encoding="utf-8")
    rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    read, = [row for row in rows if row["line"] == 7]
    again, = [row for row in rows if row["line"] == 8]
    require(read["code"] == "E123" and read.get("mutation") == dict(file=NAME, line=8, col=12), binary, rows)
    require(again["code"] == "E123" and "mutation" not in again, binary, rows)
    human = run(binary, wd, NAME).stderr.decode()
    require(human.count(f"{NAME}:8:12: note:") == 1 and f"{NAME}:4:2: note:" not in human, binary, human)


def check(binary, wd):
    prior_close(binary, wd)
    for label, source, conflict, cleanup, place in CASES:
        (wd / NAME).write_text(HEADER + source + REFS + "main() uses io: probe(true)\n", encoding="utf-8")
        result = run(binary, wd, NAME, "--json")
        require(result.returncode == 1, binary, label, result)
        rows = json.loads(result.stdout)["errors"]
        msg = f"cannot manually close '{place}' (already scheduled in 'defer')"
        row, = [row for row in rows if row["msg"] == msg and (row["line"], row["col"]) == conflict]
        require((row["code"], row["file"], row["line"], row["col"]) == ("E123", NAME, *conflict), binary, label, row)
        trace = [(CONFLICT, *conflict)]
        if cleanup:
            trace.append((CLEANUP, *cleanup))
        require(row["timeline"] == events(*trace), binary, label, row)
        require(not {"origin", "binding", "mutation", "fix", "suggest"}.intersection(row), binary, label, row)
        result = run(binary, wd, NAME)
        require(result.returncode == 1, binary, label, result)
        human = result.stderr.decode()
        header = f"{NAME}:{conflict[0]}:{conflict[1]}: error[E123]: {msg}"
        section = human.split(header, 1)[1].split("error[", 1)[0]
        if cleanup:
            display = f"  timeline: conflict at {conflict[0]}:{conflict[1]} -> deferred cleanup at {cleanup[0]}:{cleanup[1]}"
            require(display in section.splitlines(), binary, label, section)
        else:
            require("  timeline: " not in section, binary, label, section)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-deferred-close-") as folder:
        check(args.qq.resolve(), Path(folder))
    print("PASS scheduled manual close timelines")
