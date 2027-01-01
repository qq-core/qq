#!/usr/bin/env python3
"""Check which interface receivers survive a copy from an inline array."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import check
else:
    from test_scfg_cutover_gate import check


HEADER = """iface Tick: tick()
struct Clock: time uint
Clock.tick(): time++
struct Entry: timer Tick
advance(timer Tick, sample const *Clock):
 timer.tick()
 previous=sample.time
"""


def cases():
    # Both arms can supply the receiver. A neighboring entry stays independent.
    first = " first=[Entry{&a},Entry{&b}]\n"
    for name, params, body, candidates, selected in (
        ("same", "a,b,c", first + """ choice=first[0]
 if switch_at>0: choice=first[1]
""", "abc", "ab"),
        ("different", "a,b,c,d", first + """ second=[Entry{&c},Entry{&d}]
 choice=first[0]
 if switch_at>0: choice=second[1]
""", "abcd", "ad"),
        ("runtime", "a,b,c", first + " choice=first[switch_at]\n", "abc", "ab"),
        ("constant", "a,b,c", first + " choice=first[1]\n", "abc", "b"),
    ):
        prefix = HEADER + f"choose({params} Clock,switch_at uint):\n" + body
        for owner in candidates:
            source = prefix + f" advance(choice.timer,&{owner})\n"
            expected = [("E132", len(source.splitlines()), 2)] if owner in selected else []
            yield f"{name}_{owner}", source, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    compiler = parser.parse_args().qq.resolve()
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_record_copies_") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            observed, other, _ = check(compiler, path)
            if observed != Counter(expected) or other:
                print(f"FAIL {name}", observed, other, "expected", expected)
                continue
            passed += 1
    print(f"Array record copies passed {passed}/{total} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
