#!/usr/bin/env python3
"""Keep proven defer sites when another error prevents graph enrichment."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_diag_timeline import CLEANUP, CONFLICT, CUTOVER, MOVE, NAME, OWNER, ROOT, events, run


TYPES = """struct Item: n uint
Item.close() uses io: print_u(n)
struct Holder: p,q *Item
struct Box: h Holder
"""
ERROR = "unrelated(): _=missing\n"
MAIN = "main() uses io:\n a=Item{1}; b=Item{2}; c=Item{3}; d=Item{4}\n box=Box{Holder{&a,&b}}\n"
SET = " box.h=Holder{&c,&d}\n"
FIRST = " defer box.h.p.close()\n"
SECOND = " defer box.h.q.close()\n"
ZERO_PIN = """struct Maybe: p *Item,item Item
struct BoxMaybe: h Maybe
main() uses io:
 a=Item{1}; b=Item{2}; box=BoxMaybe{Maybe{&a,Item{3}}}
 defer box.h.p.close()
 defer box.h.item.close()
 box.h=Maybe{&b,Item{4}}
"""

CASES = (
    ("ancestor", ERROR + MAIN + FIRST + SET, "box.h", (10, 2), (9, 2), None),
    ("direct", ERROR + MAIN + FIRST + " box.h.p=&c\n", "box.h.p", (10, 2), (9, 2), None),
    ("nested", ERROR + MAIN + FIRST + " defer { defer box.h.p=&c }\n", "box.h.p", (10, 16), (9, 2), None),
    ("detached", ERROR + MAIN + " defer { defer box.h.p.close(); defer box.h.p=&c }\n", "box.h.p", (9, 39), (9, 10), None),
    ("grouped", ERROR + MAIN + " defer { box.h.p.close(); box.h.q.close() }\n" + SET, "box.h", (10, 2), (9, 2), None),
    ("ambiguous", ERROR + MAIN + FIRST + SECOND + SET, "box.h", (11, 2), None, None),
    ("split frames", ERROR + MAIN + FIRST + " defer { defer box.h.q.close(); defer box.h=Holder{&c,&d} }\n", "box.h", (10, 39), None, None),
    ("zero pin overlap", ERROR + ZERO_PIN, "box.h", (12, 2), (10, 2), None),
    ("graph", MAIN + FIRST + SET, "box.h", (9, 2), (8, 2), (7, 2)),
)


def require(ok, *details):
    if not ok:
        raise AssertionError(details)


def projected_close(binary, wd):
    (wd / NAME).write_text("""struct Item: n uint
Item.close(): _=n
struct Pair: a,b Item
f(p Pair,c bool):
 q=p
 defer p.a.close(); defer p.b.close()
 if c: return
 _=q.a.n
""", encoding="utf-8")
    # Cleanup runs in reverse. Each close needs its own move history, even on one line.
    expected = [events((OWNER, 4, 3), (MOVE, 5, 4), (CONFLICT, 6, col), (CLEANUP, 6, col - 6))
                for col in (27, 8)]
    for flags in ((), (CUTOVER,)):
        rows = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
        require([row["timeline"] for row in rows] == expected, binary, flags, rows)
        require(all(row["code"] == "E123" for row in rows), binary, flags, rows)


def check(binary, wd):
    projected_close(binary, wd)
    for label, body, place, conflict, cleanup, owner in CASES:
        (wd / NAME).write_text(TYPES + body, encoding="utf-8")
        machine = run(binary, wd, NAME, "--json")
        require(machine.returncode == 1, binary, label, machine)
        rows = json.loads(machine.stdout)["errors"]
        if body.startswith(ERROR):
            require((rows[0]["code"], rows[0]["line"], rows[0]["col"]) == ("E108", 5, 16), binary, label, rows)
        msg = f"cannot reassign '{place}' while managed by 'use'/'defer'"
        matching = [row for row in rows if row["msg"] == msg]
        require(len(matching) == 1, binary, label, rows)
        row, = matching
        require((row["code"], row["line"], row["col"]) == ("E123", *conflict), binary, label, row)
        sites = [(CONFLICT, *conflict)]
        labels = [f"conflict at {conflict[0]}:{conflict[1]}"]
        if cleanup:
            sites.append((CLEANUP, *cleanup))
            labels.append(f"deferred cleanup at {cleanup[0]}:{cleanup[1]}")
        if owner:
            sites.insert(0, (OWNER, *owner))
            labels.insert(0, f"owner created at {owner[0]}:{owner[1]}")
        require(row["timeline"] == events(*sites), binary, label, row, sites)
        require("origin" not in row and "suggest" not in row, binary, label, row)
        plain = run(binary, wd, NAME)
        require(plain.returncode == 1, binary, label, plain)
        head = f"{NAME}:{conflict[0]}:{conflict[1]}: error[E123]: {msg}".encode()
        require(head in plain.stderr, binary, label, plain.stderr)
        block = plain.stderr[plain.stderr.index(head):].split(b"\n" + NAME.encode() + b":", 1)[0]
        display = [line for line in block.splitlines() if line.startswith(b"  timeline: ")]
        expected = [b"  timeline: " + " -> ".join(labels).encode()] if cleanup else []
        require(display == expected, binary, label, display, expected)

    valid = MAIN + FIRST + " box.h.q=&d\n (*box.h.p).n=7\n"
    (wd / NAME).write_text(TYPES + valid, encoding="utf-8")
    clean = run(binary, wd, NAME, "--json", status=0)
    require(clean.returncode == 0 and json.loads(clean.stdout) == {"ok": True}, binary, clean)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-deferred-projection-") as folder:
        check(args.qq.resolve(), Path(folder))
    print("PASS deferred projection timelines")
