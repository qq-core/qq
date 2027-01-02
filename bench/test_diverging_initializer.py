#!/usr/bin/env python3
"""Check typed scalar initializers whose conditional arms terminate."""

import argparse
import json
from pathlib import Path
import tempfile

from test_diverging_return import ROOT, run


MUTABLE = """choose(pick bool) uint uses io:
 x byte=if pick: exit(17) else: exit(19)
 x=73
 puts("reached after exit")
 x as uint
main() uint uses io: choose({choice})
"""

NO_TAIL = """choose(n uint) uint uses io:
 x bool=if n==0: exit(29) elif n==1: exit(31) else: exit(37)
main() uint uses io: choose(1)
"""

HELPER = """read(pick bool) uint uses io: stop(pick)
stop(pick bool) uses io:
 x uint=if pick: exit(17) else: exit(19)
main() uint uses io: read(false)
"""

NESTED = """choose(pick bool) uint uses io:
 if pick:
  x uint=if pick: exit(17) else: exit(19)
 else: return 29
 puts("reached after outer if")
"""

TRAP = """choose(pick bool) uint uses panic:
 x uint=if pick:
  assert(false)
 else:
  trap()
 x
main() uint uses panic: choose({choice})
"""

TRACE_AND_EXIT = """choose(pick bool) uint uses io:
 x uint=if pick {
  if pick: return 23
  exit(17)
 } else {
  puts("leaving")
  exit(19)
 }
 x
main() uint uses io: choose(CHOICE)
"""

RUNTIME = (
    (MUTABLE.format(choice="true"), 17, ""),
    (MUTABLE.format(choice="false"), 19, ""),
    (NO_TAIL, 31, ""),
    (HELPER, 19, ""),
    (NESTED + "main() uint uses io: choose(true)\n", 17, ""),
    (NESTED + "main() uint uses io: choose(false)\n", 29, ""),
    (TRACE_AND_EXIT.replace("CHOICE", "true"), 23, ""),
    (TRACE_AND_EXIT.replace("CHOICE", "false"), 19, "leaving\n"),
)

INFER_FORWARD = """main() uint uses io: return choose(false)
choose(pick bool) uses io:
 if pick:
  x uint=if pick: exit(17) else: exit(19)
 else: 29
"""

INVALID = (
    (
        HELPER.replace(": exit(17)", " { if pick: return; exit(17) }"),
        ("E116", "function 'read' must return a value on all paths"),
    ),
    (
        """exit(n uint) { _=n }
choose(pick bool) uint:
 x uint=if pick: exit(17) else: exit(19)
 x
""",
        ("E116", "got 'void'"),
    ),
    (
        "choose(pick bool) uint uses panic:\n x uint=if pick: assert(pick) else: trap()\n x\n",
        ("E116", "got 'void'"),
    ),
    (
        "choose(pick bool) uint uses io:\n x=if pick: exit(17) else: exit(19)\n x\n",
        ("E116", "must produce a value"),
    ),
    (
        "choose(pick bool) uint:\n x uint=if pick: trap() else: exit(19)\n x\n",
        ("E105", "io panic"),
    ),
    (
        NESTED.replace(" else: return 29\n", ""),
        ("E116", "must return a value on all paths"),
    ),
    (
        NESTED.replace("else: return 29", "else: return"),
        ("E116", "missing return value of type 'uint'"),
    ),
    (
        'choose(pick bool) uint uses io:\n x uint=if pick: exit("bad") else: exit(19)\n',
        ("E116", "argument 1 of 'exit' expects 'uint'"),
    ),
    (INFER_FORWARD, ("E116", "expected 'uint', got 'void'")),
    (
        "exit(n uint) { _=n }\n" + TRACE_AND_EXIT.replace("CHOICE", "false"),
        ("E116", "got 'void'"),
    ),
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-diverging-initializer-") as directory:
        source = Path(directory, "main.qq")
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for text, status, stdout in RUNTIME:
                source.write_text(text, encoding="utf-8")
                for target in ("interp", "native"):
                    result = run(exe, source, "run", "-t", target)
                    actual = result.returncode, result.stdout, result.stderr
                    if actual != (status, stdout, ""):
                        raise AssertionError((exe, target, result))
            for choice in ("true", "false"):
                source.write_text(TRAP.format(choice=choice), encoding="utf-8")
                for target in ("interp", "native"):
                    result = run(exe, source, "run", "-t", target)
                    trapped = result.stderr.startswith("qq trap ") or "trapped with code 0x" in result.stderr
                    if (result.returncode, result.stdout, trapped) != (1, "", True):
                        raise AssertionError((exe, target, choice, result))
            for text, (code, message) in INVALID:
                source.write_text(text, encoding="utf-8")
                result = run(exe, source, "check", "--json")
                row = json.loads(result.stdout)
                errors = [(e["code"], message in e["msg"]) for e in row["errors"]]
                if (result.returncode, row["ok"], errors) != (1, False, [(code, True)]):
                    raise AssertionError((exe, row))
                if text == INFER_FORWARD and row["errors"][0]["line"] != 1:
                    raise AssertionError((exe, row))
    print("PASS diverging scalar initializers in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
