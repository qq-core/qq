#!/usr/bin/env python3
"""Check the original owner and pending cleanup reported for a managed binding."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_diag_timeline import CLEANUP, CONFLICT, NAME, OWNER, ROOT, events, run


HEAD = """struct Hold: n uint
Hold.close() uses io: print_u(n)
probe(flag bool) uses io:
"""


CASES = (
    (
        "conditional rebind followed by close",
        " use x=Hold{1}\n if flag: x=Hold{2}\n x.close()\n",
        (((5, 11), (4, 2), (4, 2)), ((6, 2), (4, 2), (4, 2))),
    ),
    (
        "tuple rebind of a shadowing local",
        " use x=Hold{1}\n if flag:\n  use x=Hold{2}\n  x,k=(Hold{3},4)\n  _=k\n  x.close()\n",
        (((7, 3), (6, 3), (6, 3)), ((9, 3), (6, 3), (6, 3))),
    ),
    (
        "inner defer closes a managed value after a rejected rebind",
        " use x=Hold{1}\n x=Hold{2}\n defer { defer x.close() }\n",
        (((5, 2), (4, 2), (4, 2)), ((6, 16), (4, 2), (4, 2))),
    ),
    (
        "defer after a possible earlier replacement",
        " x=Hold{1}\n if flag: x=Hold{2}\n defer x.close()\n x=Hold{3}\n",
        (((7, 2), None, (6, 2)),),
    ),
    (
        "remaining cleanup across nested defers",
        " x=Hold{1}\n defer x.close()\n defer { defer { x=Hold{2} } }\n",
        (((6, 18), None, (5, 2)),),
    ),
    (
        "use with a pointer to an existing owner",
        " a=Hold{1}\n b=Hold{2}\n use p=&a\n p=&b\n",
        (((7, 2), None, (6, 2)),),
    ),
    (
        "use with no cleanup",
        " a=1\n b=2\n use p=&a\n p=&b\n _=*p\n",
        (((7, 2), None, None),),
    ),
    (
        "typed shadowing inside a defer and an update to an owning field",
        " use x=Hold{1}\n x.n=2\n defer:\n  x Hold=Hold{3}\n  _=x.n\n",
        (),
    ),
    (
        "rebind after the defer has run",
        " x=Hold{1}\n if flag: defer x.close()\n else: x.close()\n x=Hold{2}\n _=x.n\n",
        (),
    ),
)


def timeline(at, owner, cleanup):
    sites = [(CONFLICT, *at)]
    labels = [f"conflict at {at[0]}:{at[1]}"]
    if owner:
        sites.insert(0, (OWNER, *owner))
        labels.insert(0, f"owner created at {owner[0]}:{owner[1]}")
    if cleanup:
        sites.append((CLEANUP, *cleanup))
        labels.append(f"deferred cleanup at {cleanup[0]}:{cleanup[1]}")
    return events(*sites), " -> ".join(labels).encode()


def require(ok, *details):
    if not ok:
        raise AssertionError(details)


def cases():
    for label, body, expected in CASES:
        yield label, HEAD + body + "main() uses io: probe(true)\n", expected, None
    # Global initializers have no function-local name table.
    for assignment in ("thing=R{2}", "thing,_=(R{2},1)", "_,thing=(1,R{2})"):
        source = """struct R {x uint}
R.close(): _=x
mut G=if true {
 use thing=R{1}
 %s
 0
} else {0}
""" % assignment
        yield assignment, source, (((5, 2), (4, 2), (4, 2)),), "cannot reassign 'thing' while managed by 'use'/'defer'"


def check(binary, wd):
    for label, source, expected, message in cases():
        (wd / NAME).write_text(source, encoding="utf-8")
        status = int(bool(expected))
        machine = run(binary, wd, NAME, "--json", status=status)
        require(machine.returncode == status, binary, label, machine)
        rows = json.loads(machine.stdout).get("errors", [])
        require(len(rows) == len(expected), binary, label, rows)
        plain = run(binary, wd, NAME, status=status)
        require(plain.returncode == status, binary, label, plain)
        human = plain.stderr
        lines = [line for line in human.splitlines() if line.startswith(b"  timeline: ")]
        for row, (at, owner, cleanup) in zip(rows, expected):
            require((row["code"], row["line"], row["col"]) == ("E123", *at), binary, label, row)
            if message:
                require(row["msg"] == message and message.encode() in human, binary, label, row, human)
            exact, display = timeline(at, owner, cleanup)
            require(row["timeline"] == exact, binary, label, exact, row)
            require(not {"origin", "binding", "mutation", "fix", "suggest"}.intersection(row), binary, label, row)
            if cleanup:
                require(b"  timeline: " + display in lines, binary, label, display, human)
        require(len(lines) == sum(cleanup is not None for _, _, cleanup in expected), binary, label, human)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-managed-use-") as folder:
        check(args.qq.resolve(), Path(folder))
    print("PASS managed binding timelines")
