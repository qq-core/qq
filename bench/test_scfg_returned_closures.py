#!/usr/bin/env python3
"""Check capture loans and writes through returned closures."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import check


OWNER = """struct Owner: n uint
Owner.view() const *uint: &n
Owner.mutate(): n+=1
Owner.close(): n=0
"""


def cases():
    yield "nested_stale", [("E122", 7, 12), ("E122", 7, 17), ("E130", 11, 4)], OWNER + """main():
 o=Owner{1}
 make=|| { || { || o.view() } }
 mid=make()
 read=mid()
 o.close()
 _=read()
"""
    # The outer thunk uses a. Only the returned closures capture b.
    yield "nested_disjoint", [("E122", 8, 24), ("E122", 8, 29)], OWNER + """main() uint:
 a=Owner{1}
 b=Owner{2}
 make=|| { _=a.view(); || { || b.view() } }
 mid=make()
 read=mid()
 a.mutate()
 p=read()
 *p
"""
    yield "joined_writes", [("E122", 9, 21), ("E122", 9, 41), ("E130", 13, 3)], OWNER + """f(flag bool) uint:
 a=Owner{1}
 b=Owner{2}
 p=b.view()
 make=|| { if flag: || a.mutate() else: || b.mutate() }
 write=make()
 if flag { copy=write; write=copy }
 write()
 *p
"""
    # Returning an existing closure keeps the selected thunk and its environment.
    yield "forwarded_writer", [("E130", 16, 3)], OWNER + """main() uint:
 a=Owner{1}
 b=Owner{2}
 p=b.view()
 change=|| b.mutate()
 other=|| { _=a.view(); change }
 identity=|| other
 factory=identity()
 write=factory()
 a.mutate()
 write()
 *p
"""

    # A returned literal can share a branch join with an unknown callback.
    yield "mixed_unknown_globals", [("E122", 5, 21), ("E130", 8, 3)], """mut global_count uint=0
f(flag bool, callback Fn() uint uses state) uint uses state:
 p=&global_count
 quiet Fn() uint uses state=|| 1
 make=|| { if flag: || quiet() else: callback }
 run=make()
 _=run()
 *p
"""

    # Returning the same capture twice needs a report at each return, once.
    yield "forwarded_returns", [("E122", 5, 15), ("E122", 6, 2)], """bad(c bool) Fn() uint:
 x=42
 read=|| x
 forward=|| read
 if c: return forward()
 forward()
"""
    # The store borrows the same local but is independent of the return.
    yield "forwarded_store", [("E122", 5, 2), ("E122", 6, 2)], """bad(out **uint) Fn() uint:
 x=42
 read=|| x
 forward=|| read
 *out=&x
 forward()
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("use distinct Stage 0 and Selfhost executables")
    count = 0
    failures = []
    with tempfile.TemporaryDirectory(prefix="scfg_returned_closures_") as folder:
        for name, expected, code in cases():
            path = Path(folder) / f"{name}.qq"
            path.write_text(code)
            reports = [check(tool, path) for tool in binaries]
            if reports[0] != reports[1] or reports[0][:2] != (Counter(expected), 0):
                failures.append((name, expected, [report[:2] for report in reports]))
            count += 1
    for failure in failures:
        print("FAIL", failure)
    print(f"Returned closure loans passed for {count - len(failures)}/{count} paired cases")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
