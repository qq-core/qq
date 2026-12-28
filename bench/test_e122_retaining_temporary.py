#!/usr/bin/env python3
"""Check that a temporary view gets the repair for the way it is retained."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
IMPORT = "import std/str\n"
SAVE = IMPORT + 'mut saved str = ""\nsave(s str) uses state: saved=s\n'
CALL = "bad() uses alloc state: "
TEMP = 'str.buf_from("x")'
GLOBAL = "this argument borrows a temporary owner. Pass data with global lifetime or have the callee make an owned copy"
NOTE = "this call may store the view in a global"
LOCAL = "cannot keep a view of a temporary owner (bind the owner first)"
LOCAL_SAVE = IMPORT + "struct Saved: s str\nsave(dst *Saved, s str): dst.s=s\n"

GLOBAL_CASES = (
    SAVE + CALL + f"~save(@{TEMP})\n",
    SAVE + "relay(s str) uses state: save(s)\n" + CALL + f"~relay(@{TEMP}.as_str())\n",
    SAVE + "struct Sink: n uint\nSink.put(s str) uses state: saved=s\n"
    + f"bad() uses alloc state:\n sink=Sink{{0}}\n ~sink.put(@{TEMP})\n",
    SAVE + "iface Sink: put(s str) uses state\nstruct Saver: n uint\nSaver.put(s str) uses state: saved=s\n"
    + f"bad() uses alloc state:\n saver=Saver{{0}}\n s Sink=&saver\n ~s.put(@{TEMP})\n",
    SAVE + f"bad() uses alloc state:\n f=save\n ~f(@{TEMP})\n",
    SAVE + "bad() uses alloc state:\n f Fn(str) void uses state = |v| { saved=v }\n"
    + f" ~f(@{TEMP})\n",
    IMPORT + 'mut first str=""\nmut second str=""\n'
    + "save(left,right str) uses state:\n first=left\n second=right\n"
    + CALL + f'~save(right=@{TEMP},left=@str.buf_from("y"))\n',
)


def sites(marked):
    found = {"@": [], "~": []}
    source = []
    for line, row in enumerate(marked.splitlines(), 1):
        stripped = ""
        for char in row:
            if char in found:
                found[char].append((line, len(stripped) + 1))
            else:
                stripped += char
        source.append(stripped)
    return "\n".join(source) + "\n", found["@"], found["~"]


def check(driver, source):
    def run(marked, *flags, msg=None, note=None):
        text, primaries, origins = sites(marked)
        source.write_text(text, encoding="utf-8")
        args = [driver, "check", "--no-cache", *flags, source.name]
        proc = subprocess.run([*args, "--json"], cwd=source.parent, text=True,
                              env={"QQ_STD": str(ROOT / "std")}, capture_output=True, timeout=30)
        payload = json.loads(proc.stdout)
        errors = payload.get("errors", [])
        if proc.returncode != bool(primaries) or payload["ok"] != (not primaries):
            raise AssertionError((driver.name, text, proc.returncode, payload, proc.stderr))
        expected = [{"code": "E122", "file": source.name, "line": line, "col": col, "msg": msg}
                    for line, col in primaries]
        for row, origin in zip(expected, origins * len(expected)):
            line, col = origin
            row["origin"] = {"file": source.name, "line": line, "col": col, "reason": note, "chain": []}
        for row in errors:
            row.pop("level", None)
        if errors != expected:
            raise AssertionError((driver.name, text, errors, expected))
        if not flags and origins:
            plain = subprocess.run(args, cwd=source.parent, text=True, env={"QQ_STD": str(ROOT / "std")},
                                   capture_output=True, timeout=30)
            log = plain.stdout + plain.stderr
            missing = [(line, col) for line, col in origins if f"{source.name}:{line}:{col}: note: {note}" not in log]
            if plain.returncode != 1 or missing:
                raise AssertionError((driver.name, text, plain.returncode, missing, log))

    for flags in ((), ("--safety-cfg-shadow",)):
        for source_text in GLOBAL_CASES:
            run(source_text, *flags, msg=GLOBAL, note=NOTE)
        run(SAVE + f'bad() uses alloc state:\n b={TEMP}\n @save(~b)\n', *flags,
            msg="call may store a local reference in a global (pass a value or borrow global data)",
            note="argument 1 borrows local data")
        run(LOCAL_SAVE + f'bad() uint uses alloc:\n dst=Saved{{""}}\n save(&dst,@{TEMP})\n dst.s.len\n',
            *flags, msg=LOCAL)
        run(LOCAL_SAVE + f'ok() uint uses alloc:\n b={TEMP}\n dst=Saved{{""}}\n save(&dst,b)\n dst.s.len\n', *flags)
        run(SAVE + 'ok() uses state: save("static data")\n', *flags)
        run(IMPORT + "mut saved byte[16]\nsave(s str) uses state:\n n=if s.len<16: s.len else: 16\n"
            + f' for i..n: saved[i]=s[i]\nok() uses alloc state: save({TEMP})\n', *flags)
        run(IMPORT + f'read(s str) uint: s.len\nok() uint uses alloc: read({TEMP})\n', *flags)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-retaining-temporary-") as tmp:
        for driver in (args.qqc.resolve(), args.qq.resolve()):
            check(driver, Path(tmp) / "main.qq")
    print("PASS 52 E122 temporary view and lifetime checks in both compilers")


if __name__ == "__main__":
    main()
