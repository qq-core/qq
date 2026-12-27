#!/usr/bin/env python3
"""Check which typed reads transfer ownership out of a use binding."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from cases.discard import CASES
from scfg_cutover_report import check_report

ROOT = Path(__file__).resolve().parents[1]
ITEM = """struct Item: n uint
Item.close(): n=0
take(item Item) uint: item.n
read(item const *Item) uint: item.n
"""
ENUM = """enum Choice: Empty, Present(Item)
Choice.close(): _=0
"""


def cases():
    discard = next(c for c in CASES if c.name == "m3b_discard_use")
    yield "matrix_discard", discard.code, ((10, 4, "x"),)
    yield "return_argument", ITEM + """returned() Item:
 use item=Item{1}
 return item
passed() uint:
 use left=Item{2}; use right=Item{3}
 take(left)+take(right)
""", ((7, 9, "item"), (10, 7, "left"), (10, 18, "right"))
    yield "match", ITEM + ENUM + """choose() uint:
 use owner=Choice.Present(Item{1})
 match owner { .Empty: 0, .Present(value): take(value) }
""", ((9, 8, "owner"),)
    yield "optional", ITEM + """some() ?Item: Item{1}
choose():
 use owner=some()
 if item=owner: _=item.n
""", ((8, 10, "owner"),)
    yield "scopes", ITEM + """check():
 use item=Item{1}
 if true:
  item Item=Item{2}
  _=item
 defer: trust { _=item }
""", ((10, 19, "item"),)
    yield "read_only", ITEM + ENUM + """check() uint:
 use item=Item{1}
 child=Item{2}
 use p=&child
 q=p
 use choice=Choice.Present(Item{3})
 read(&item)+q.n+(match choice { .Empty: 0, .Present(_): 1 })
""", ()


def check(binary, path, expected):
    run = subprocess.run(
        [str(binary), "check", "--json", "--no-cache", "--safety-cfg-cutover", str(path)],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True, text=True, timeout=30,
    )
    rows = check_report(json.loads(run.stdout), run.returncode, require_solver_work=True)
    assert all(Path(row["file"]).resolve() == path for row in rows), (binary, path.name, rows)
    got = tuple((row["line"], row["col"], row["code"], row["msg"]) for row in rows)
    want = tuple(
        (line, col, "E123", f"cannot move '{name}' from a 'use' binding (bind without 'use' to transfer ownership)")
        for line, col, name in expected
    )
    assert run.returncode == int(bool(want)) and got == want, (binary, path.name, got, want)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", required=True, type=Path)
    parser.add_argument("--qq", required=True, type=Path)
    args = parser.parse_args()
    tested = list(cases())
    with tempfile.TemporaryDirectory() as folder:
        for name, code, expected in tested:
            path = Path(folder).resolve() / (name + ".qq")
            path.write_text(code, encoding="utf-8")
            assert check(args.qqc.resolve(), path, expected) == check(args.qq.resolve(), path, expected)
    print(f"Managed owner moves passed for {len(tested)} paired cases")


if __name__ == "__main__":
    main()
