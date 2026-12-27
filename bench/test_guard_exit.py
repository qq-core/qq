#!/usr/bin/env python3
"""Check that statement guards use the resolved exit behavior of their fallback."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ENTRY = """probe(ok bool) uint uses io:
 ok else { _=exit(61) }
 6
main() uint uses io:
 if probe(true)!=6: return 99
 probe(false)
"""
REFLECT = """probe<T>(value T) T uses io:
 T.size==1 else { _=exit(66) }
 value
main() uint uses io: probe<uint>(6)
"""
FOLDED = """fold<T>(value T) T:
 T.size==1 else { if T.size==8 { return value } }
 value
"""
CONTROLS = """import std/str
ret(ok bool) uint:
 ok else { return 3 }
 4
fall(ok bool) uint!stop:
 ok else { fail stop }
 5
count(skip bool) uint:
 n=0
 for i..3:
  (i==1 || !skip) else { continue }
  n++
  (i==1) else { break }
 n
plain(ok bool) uint:
 n=6
 if ok {} else { n=7 }
 n
maybe(ok bool) ?uint: if ok: 8 else: none
fallback(ok bool) uint:
 maybe(ok) else { 9 }
checked(ok bool, yes bool) uint uses panic:
 ok else { match yes { true: assert(false); false: trap() } }
 10
outer(ok bool) uint:
 ok else { while true { while true { break } } }
 11
read(ok bool) uint uses alloc:
 b=str.buf_from("name")
 ok else { return b.len }
 12
main() uses alloc panic:
 assert(ret(false)==3 && ret(true)==4)
 assert((fall(false) catch stop: 14)==14)
 assert(count(true)==1 && count(false)==1)
 assert(plain(true)==6 && plain(false)==7 && fallback(false)==9 && fallback(true)==8)
 assert(checked(true,false)==10 && outer(true)==11 && read(false)==4)
"""
INVALID = (
    ("named_exit", "exit(n uint) {}\n" + ENTRY.replace("_=exit(61)", "exit(61)"),
     "E018", "can fall through"),
    ("inline_trap", "trap() {}\nf(ok bool) uint:\n ok else trap()\n 6\n",
     "E018", "can fall through"),
    ("partial_match", ENTRY.replace("_=exit(61)", "match ok { true: exit(61) }"),
     "E018", "can fall through"),
    ("loop_break", ENTRY.replace("_=exit(61)", "while true { break }"),
     "E018", "can fall through"),
    ("reflected_if", REFLECT.replace("T.size==1", "T.size==value").replace("_=exit(66)", "wait()")
     .replace("probe<T>", "wait() {}\nprobe<T>"),
     "E018", "can fall through"),
    ("reflected_scope", "exit(n uint) {}\n" + REFLECT.replace("_=exit(66)", "exit(66)"),
     "E018", "can fall through"),
    ("ordinary_mono", "exit(n uint) {}\n" + """probe<T>(ok bool, value T) T:
 ok else { exit(61) }
 value
main() uint: probe<uint>(false,6)
""", "E018", "can fall through"),
    ("reflected_lambda", """struct Shape: size uint
exit(status uint) {}
f<T>(value T) uint:
 cb=|Shape Shape| { T.size==1 else { exit(61) }; Shape.size }
 cb(Shape{6})
main() uint: f<uint>(9)
""", "E018", "can fall through"),
    ("folded_empty", FOLDED.replace("T.size==8", "T.size==1") + "main() uint: fold<uint>(6)\n",
     "E018", "can fall through"),
    ("unknown_call", ENTRY.replace("_=exit(61)", "missing()"),
     "E108", "missing"),
    ("argument_error", ENTRY.replace("exit(61)", 'exit("bad")'),
     "E116", ""),
    ("outside_loop", ENTRY.replace("_=exit(61)", "break"),
     "E119", "enclosing loop"),
    ("missing_effect", ENTRY.replace(" uses io", "", 1),
     "E105", ""),
)


def run(exe, source, *args):
    return subprocess.run(
        [exe, *args, source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=30, check=False,
    )


def check(exe, path, *flags, status=0):
    result = run(exe, path, "check", "--json", *flags)
    assert result.returncode == status, (exe, path, result)
    payload = json.loads(result.stdout)
    assert payload["ok"] == (status == 0), (exe, path, payload)
    return payload.get("errors", [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    pair = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-guard-exit-") as directory:
        root = Path(directory)
        good = (
            ("entry", ENTRY, 61), ("reflect", REFLECT, 66), ("controls", CONTROLS, 0),
            ("folded_live", FOLDED + "main() uint: fold<uint>(6)\n", 6),
        )
        for name, source, status in good:
            path = root / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            for exe in pair:
                assert check(exe, path) == []
                assert check(exe, path, "--safety-cfg-cutover") == []
                for target in (("interp", "native") if name != "controls" else ("interp",)):
                    result = run(exe, path, "run", "-t", target)
                    assert result.returncode == status and not result.stdout, (exe, name, target, result)
        for name, source, code, hint in INVALID:
            path = root / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            snapshots = []
            for exe in pair:
                errors = check(exe, path, status=1)
                assert [error["code"] for error in errors] == [code], (exe, name, errors)
                error = errors[0]
                assert hint in error["msg"], (exe, name, error)
                if code == "E018":
                    line, body = next((i, row) for i, row in enumerate(source.splitlines(), 1) if " else " in row)
                    assert (error["line"], error["col"]) == (line, body.index(" else ") + 7), (exe, name, error)
                    snapshots.append(error["msg"])
            if snapshots:
                assert snapshots[0] == snapshots[1], (name, snapshots)
    print("Guard exits agree in Stage 0 and Selfhost across both checker modes")


if __name__ == "__main__":
    main()
