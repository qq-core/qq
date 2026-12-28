#!/usr/bin/env python3
"""Report a moved receiver once without hiding distinct reads or closes."""

import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import ROOT, invoke


HANDLE = """struct Handle: n uint
Handle.close(): n=0
"""
FALLIBLE = HANDLE + """try_take(h Handle, bad bool) !lost:
 if bad: fail lost
 _=h.n
probe(h Handle, bad bool):
 try_take(h, bad) !_: {
  h.close()
 }
"""
TWO_MOVES = HANDLE + """sink(h Handle): _=h.n
probe(h,k Handle):
 sink(h)
 sink(k)
"""
DEFER_EXITS = " if b: return\n if !b: return\n"


def moved(line, col, action, owner, move_line, move_col=7):
    return (line, col, f"{action} of moved owning value '{owner}'", move_line, move_col)


CASES = (
    ("fallible-move", FALLIBLE, (moved(8, 3, "close", "h", 7, 11),)),
    ("fallible-borrow", FALLIBLE.replace("try_take(h Handle", "try_take(h const *Handle")
     .replace("try_take(h, bad)", "try_take(&h, bad)"), ()),
    ("close-and-read", TWO_MOVES + " h.close(); _=k.n\n",
     (moved(7, 2, "close", "h", 5), moved(7, 15, "use", "k", 6))),
    ("read-and-two-closes", TWO_MOVES + " _=k.n; h.close(); k.close()\n",
     (moved(7, 4, "use", "k", 6), moved(7, 9, "close", "h", 5), moved(7, 20, "close", "k", 6))),
    ("double-close", HANDLE + """probe(h Handle):
 h.close()
 h.close()
""", ((5, 2, "double-close of already-closed 'h'", 4, 2),)),
    ("deferred-moved-close", HANDLE + """sink(h Handle): _=h.n
probe(h Handle,b bool):
 sink(h)
 defer h.close()
""" + DEFER_EXITS, (moved(6, 8, "close", "h", 5),)),
    ("deferred-two-closes", TWO_MOVES.replace("h,k Handle", "h,k Handle,b bool")
     + " defer { h.close(); k.close() }\n" + DEFER_EXITS,
     (moved(7, 10, "close", "h", 5), moved(7, 21, "close", "k", 6))),
    ("deferred-double-close", HANDLE + """probe(h Handle,b bool):
 h.close()
 defer h.close()
""" + DEFER_EXITS, ((5, 8, "double-close of already-closed 'h'", 4, 2),)),
)


def positions(rows, path):
    for row in rows:
        origin = row.get("mutation")
        if (row["level"] != "error" or row["code"] != "E123" or not origin
                or (path.parent / row["file"]).resolve() != path
                or (path.parent / origin["file"]).resolve() != path):
            raise ValueError(f"unexpected diagnostic {row}")
        yield row["line"], row["col"], row["msg"], origin["line"], origin["col"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder).resolve() / "main.qq"
        for name, source, expected in CASES:
            path.write_text(source, encoding="utf-8")
            case = Case(name, "temporal", "check", "err:E123" if expected else "pass", source)
            reports = []
            for binary in binaries:
                rows, marker, status = invoke(binary, case, path.name, path.parent, ROOT, ("--no-cache",), 60,
                                              require_solver_work=True)
                actual = tuple(positions(rows, path))
                if not marker["frontend_ok"] or status != int(bool(expected)) or actual != expected:
                    raise SystemExit(f"{binary.name} {name} expected {expected}, got {actual}")
                reports.append(rows)
            if reports[0] != reports[1]:
                raise SystemExit(f"{name} compiler diagnostics differ")
    print(f"PASS {len(CASES)} moved-close and cleanup cases in both compilers")


if __name__ == "__main__":
    main()
