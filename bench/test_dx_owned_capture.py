#!/usr/bin/env python3
"""Check the ordinary owned closure capture diagnostic and its repair."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASE = "owned closure cannot capture borrowed or arena-backed value"
HINT = " (capture its buffer or copy with 'str.buf_from', then read it with '.as_str()' inside the closure)"
PAYLOAD = 'bad(if true { view="borrowed"; get=move || { view.len }; get() } else { 2 })'
PREAMBLE = "probe() uint!bad(uint) uses alloc:\n"
CASES = {
    "local": ("import std/str\nsize() uint uses alloc:\n owner=str.buf_from(\"hi\")\n"
              " view=owner.as_str()\n get=move || { view.len }\n get()\n", "view", True, True),
    "parameter": ("size(view str) uint uses alloc:\n get=move || { view.len }\n get()\n", "view", True, False),
    "failure": (PREAMBLE + " fail " + PAYLOAD + "\n", "view", True, True),
    "guard_failure": ("probe(ok bool) uint!bad(uint) uses alloc:\n ok else fail " + PAYLOAD + "\n 1\n", "view", True, True),
    "uninit": ("import std/mem\nprobe() uses alloc:\n slot=mem.uninit<OwnedFn() uint>()\n"
               " get=move || { _=&slot }\n", "slot", False, True),
}
REPAIRED = """import std/str
size(view str) uint uses alloc:
 owner=str.buf_from(view)
 get=move || { owner.as_str().len }
 get()
main() int uses alloc:
 owner=str.buf_from("hello")
 get=move || { owner.as_str().len }
 if get()!=5 || size("abc")!=3: return 1
 0
"""


def site(path, source, token):
    before, found, _ = source.partition(token)
    assert found, (path, token)
    return {"file": path.name, "line": before.count("\n") + 1, "col": len(before.rsplit("\n", 1)[-1]) + 1}


def run(binary, args, path):
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    return subprocess.run([str(binary), *args, path.name], cwd=path.parent, env=env,
                          capture_output=True, text=True, timeout=30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    pair = args.qqc.resolve(), args.qq.resolve()
    assert not pair[0].samefile(pair[1])
    with tempfile.TemporaryDirectory(prefix="qq-owned-capture-") as folder:
        for name, (source, local, string, has_origin) in CASES.items():
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            row = {"level": "error", "code": "E122", **site(path, source, "move ||"),
                   "msg": f"{BASE} '{local}'" + (HINT if string else "")}
            if has_origin:
                row["origin"] = {**site(path, source, local + "="), "reason": f"local '{local}' declared here", "chain": []}
            outputs = []
            for binary in pair:
                result = run(binary, ["check", "--no-cache", "--json", "--fix", "--dry-run"], path)
                assert result.returncode == 1 and json.loads(result.stdout) == {"ok": False, "errors": [row]}, (
                    binary, name, result)
                outputs.append(result.stdout)
            assert outputs[0] == outputs[1], (name, outputs)
        path = Path(folder) / "repair.qq"
        path.write_text(REPAIRED)
        for binary, flags in ((pair[0], []), (pair[1], ["--strict-borrows"])):
            result = run(binary, ["run", "-t", "interp", *flags], path)
            assert result.returncode == 0, (binary, result)
    print("PASS paired E122 capture diagnostics and both repairs")


if __name__ == "__main__":
    main()
