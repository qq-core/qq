#!/usr/bin/env python3
"""Check E135 ordering and ignore retired callback specializations."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RETIRED_CALLBACK = """pick(mode uint):
 if mode==1: return wide()
 small byte=7
 small
wide():
 value=257
 outer=move|| {
  local=value
  inner=move|| {local}
  inner()
 }
 outer()
make():
 value=pick(1)
 move|| {value}
forward():
 callback=make()
 callback()
mut from_global=_observe(forward())
main() uses state: assert(from_global==257&&_observe(forward())==257)
extern touch()
_observe<T>(value T) uint:
 if T.size==1:
  print_u(uint(value))
  touch()
 uint(value)
"""
FILES = {
    "entry.qq": """import z
import a
extern cf()
struct Box<T>: value T
Box<T>.close() uses alloc: _=self.value
first() uses alloc io mem:
 a0=Box<str>{"text"}
 b0=Box<u64>{1}
 _=a0.value
 _=b0.value
 _=z.z()
 _=a.a()
 cf()
""",
    "z.qq": "import leaf\nz() uint uses alloc: leaf.leaf()\n",
    "a.qq": "a() uint uses io: 1\n",
    "leaf.qq": "leaf() uint uses alloc: 1\n",
    "retired.qq": RETIRED_CALLBACK,
    "live.qq": RETIRED_CALLBACK + "live() uint uses io mem: _observe(byte(7))\n",
}


def effect(name: str, effects: str) -> str:
    return f"function '{name}' uses disallowed effect(s) '{effects}' in --freestanding mode"


ROWS = {
    "entry.qq": (
        (5, effect("Box$str.close", "alloc")),
        (5, effect("Box$u64.close", "alloc")),
        (6, effect("first", "alloc io")),
        (6, "function 'first' calls 'extern' function, which is disallowed in --freestanding mode"),
    ),
    "z.qq": ((2, effect("z", "alloc")),),
    "a.qq": ((1, effect("a", "io")),),
    "leaf.qq": ((1, effect("leaf", "alloc")),),
    "retired.qq": (),
    "live.qq": (
        (22, effect("_observe$u8", "io")),
        (22, "function '_observe$u8' calls 'extern' function, which is disallowed in --freestanding mode"),
        (27, effect("live", "io")),
    ),
}
CASES = (
    (("entry.qq",), ("entry.qq", "z.qq", "a.qq", "leaf.qq")),
    (("a.qq", "z.qq", "entry.qq"), ("a.qq", "z.qq", "entry.qq", "leaf.qq")),
    (("retired.qq",), ("retired.qq",)),
    (("live.qq",), ("live.qq",)),
)


def check_case(compiler: Path, cwd: Path, env: dict[str, str],
               args: tuple[str, ...], order: tuple[str, ...]) -> None:
    rows = [(f, line, msg) for f in order for line, msg in ROWS[f]]
    expected = [dict(level="error", code="E135", file=f, line=line, col=1, msg=msg) for f, line, msg in rows]
    headers = [f"{f}:{line}:1: error[E135]: {msg}" for f, line, msg in rows]
    cmd = [compiler, "check", "--no-cache"]
    status = int(bool(expected))

    def check(*flags: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*cmd, *flags, *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=15)

    hosted = check()
    if hosted.returncode != 0:
        raise RuntimeError(f"Hosted check failed with {hosted}")
    for mode in ((), ("--safety-cfg-cutover",)):
        flags = (*mode, "--freestanding")
        machine = check(*flags, "--json")
        if machine.returncode != status or machine.stderr:
            raise RuntimeError(f"Unexpected freestanding JSON command result {machine}")
        data = json.loads(machine.stdout)
        if data["ok"] != (status == 0) or data.get("errors", []) != expected:
            raise RuntimeError(f"Unexpected freestanding JSON diagnostics from {machine.args!r} with {data!r}")
        human = check(*flags)
        # Stage 0 human output uses absolute paths for imported local files.
        rendered = [line.removeprefix(f"{cwd}{os.sep}") for line in human.stderr.splitlines()
                    if ": error[E" in line]
        if human.returncode != status or rendered != headers:
            raise RuntimeError(f"Unexpected freestanding text diagnostics from {human}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-freestanding-diags-") as tmp:
        cwd = Path(tmp)
        for name, source in FILES.items():
            (cwd / name).write_text(source, encoding="utf-8")
        for compiler in (args.stage0, args.selfhost):
            for inputs, order in CASES:
                check_case(compiler.resolve(), cwd, settings, inputs, order)
    print("40 freestanding and hosted checks passed")


if __name__ == "__main__":
    main()
