#!/usr/bin/env python3
"""Locate the result arrow in a closure literal and recover its body."""

import argparse
import json
from pathlib import Path
import tempfile

from test_branch_peer_inference import ROOT, run

SCOPED = "take(f Fn() uint, n uint) uint: f()+n\nmain() uint: "
OWNED = "take(f OwnedFn() uint, n uint) uint uses alloc: f()+n\nmain() uint uses alloc: "


def invalid_cases():
    for header in ("||", "| |", "|x uint|"):
        yield False, f"main() uint:\n f={header} -> uint: 7\n 7\n"
        yield True, f"main() uint uses alloc:\n f=move {header} -> uint {{ 7 }}\n 7\n"
    yield False, SCOPED + "take((|| -> uint: 4), 3)\n"
    yield True, OWNED + "take(move | | -> uint: 4, 3)\n"
    yield True, OWNED + "take(move || -> uint, 3)\n"
    yield True, OWNED + "take(move || ->, 3)\n"
    for invalid_type in ("fn", "?fn", "const *", "?[", "(uint", "(uint, ?)", "(uint, [?]uint)"):
        yield True, OWNED + f"take(move || -> {invalid_type}, 3)\n"
    one = "take(f OwnedFn() uint) uint uses alloc: f()\nmain() uint uses alloc: "
    for malformed in ("(uint)", "(uint))", "(uint, ?))"):
        yield True, one + f"take(move || -> {malformed}\n"
    yield True, "main() uint uses alloc:\n f=[move || -> (uint, ?)]\n 7\n"
    yield False, "main() uint:\n f=|| -> (uint, ?): 7\n 7\n"
    yield False, "main() uint:\n f=|| -> (uint, ?)\n 7\n"
    yield False, "main() uint:\n f=|| -> OwnedFn() uint!retry(uint) uses io: 7\n 7\n"
    yield True, "main() uint uses alloc:\n f=move |cb OwnedFn() uint!retry|bad| -> uint: 7\n 7\n"
    yield True, "main() uint uses alloc:\n f=[move || -> uint: 7]\n 7\n"
    yield False, "main() uint:\n f=|| -> (uint, uint): (7, 8)\n 7\n"
    yield False, "main() uint:\n f=|| -> custom: 7\n 7\n"
    yield False, "main() uint:\n f=|| -> : 7\n 7\n"


VALID = (
    "main() uint:\n f Fn(uint) uint=|x uint|: x\n f(7)\n",
    "main() uint uses alloc:\n f OwnedFn(uint) uint=move |x uint| { x }\n f(7)\n",
    "call(f fn(uint) -> uint) -> uint: f(7)\nmain() -> uint: call(|x| x)\n",
    """main() uint uses alloc:
 g=move |f OwnedFn(uint) -> uint| { f(7) }
 f OwnedFn(uint) uint=move |x| { x }
 g(f)
""",
    """sum(x,y int) int: x+y
main() int:
 move int=1
 x int=2
 y int=4
 sum(move | x y | -1)+5
""",
    """struct R: n uint
take(ok bool, r R) uint: if ok: r.n else: 0
main() uint:
 move=false
 bad=false
 take(move || !bad {7})
""",
    OWNED + "take(move || { 4 }, 3)\n",
    "main() uint uses alloc:\n f=move |cb OwnedFn() uint!retry|bad| { 1 }\n 7\n",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-closure-arrow-") as folder:
        path = Path(folder) / "main.qq"
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for moved, source in invalid_cases():
                path.write_text(source, encoding="utf-8")
                result = run(exe, path, "check", "--json")
                assert (result.returncode, result.stderr) == (1, ""), (exe, source, result)
                data = json.loads(result.stdout)
                assert not data["ok"] and len(data["errors"]) == 1, (exe, source, data)
                error = data["errors"][0]
                callable_type = "OwnedFn" if moved else "Fn"
                hint = f"Remove '->' and its type. To specify the result type, use a binding of type '{callable_type}(...) T'"
                line, col = error["line"], error["col"]
                assert (error["code"], error["msg"]) == ("E010", hint), (exe, source, error)
                assert source.splitlines()[line - 1][col - 1:col + 1] == "->", (exe, source, error)
                assert "fix" not in error, (exe, source, error)
            for source in VALID:
                path.write_text(source, encoding="utf-8")
                result = run(exe, path, "run", "-t", "interp")
                assert (result.returncode, result.stdout, result.stderr) == (7, "", ""), (exe, source, result)
    print("PASS closure result arrows and callable controls in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
