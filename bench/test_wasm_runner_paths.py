#!/usr/bin/env python3
"""Exercise the module path in Node, Web and traced Wasm runners."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
LEAF = "wasm path Ω 🦊"
SOURCE = """\
import std/io
import std/os

main() int uses io:
 if os.argc()!=3||os.argv(1)!="two words Ω"||os.argv(2)!="": return 73
 io.println(os.argv(0))
 7

test "runner path": assert(6 * 7 == 42)
"""


def check(qq, root, temp):
    source = root / "probe.qq"
    source.write_text(SOURCE, encoding="utf-8")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), TMPDIR=str(temp),
                    TEMP=str(temp), TMP=str(temp))
    for key in ("QQ_WEB_EVENTS", "QQ_WEB_TRACE"):
        settings.pop(key, None)
    for target in ("wasm32", "web"):
        proc = subprocess.run(
            [qq, "run", "-t", target, source, "--", "two words Ω", ""],
            cwd=root, env=settings, capture_output=True, timeout=60,
        )
        actual = proc.stdout.decode("utf-8").strip().splitlines()
        if proc.returncode != 7 or proc.stderr or len(actual) != 1 or LEAF not in actual[0]:
            raise AssertionError(f"{target}: {proc}")
        print(f"PASS {target} module and guest argv path")
    proc = subprocess.run(
        [qq, "test", "--no-cache", "--json", "-t", "wasm32", "--trace", source],
        cwd=root, env=settings, capture_output=True, timeout=60,
    )
    if proc.returncode:
        raise AssertionError(f"traced wasm32: {proc}")
    result = json.loads(proc.stdout)
    if result["total"] != 1 or result["passed"] != 1 or result["cases"][0]["name"] != "runner path":
        raise AssertionError(f"unexpected traced Wasm test result: {result}")
    print("PASS traced wasm32 module execution")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    opts = parser.parse_args()
    if not shutil.which("node"):
        print("SKIP Node.js is unavailable")
        return
    with tempfile.TemporaryDirectory(prefix="qq-wasm-path-") as dirname:
        root = Path(dirname).resolve()
        temp = root / (LEAF + (' "quoted" \\' if os.name == "posix" else ""))
        temp.mkdir()
        check(opts.qq.resolve(), root, temp)


if __name__ == "__main__":
    main()
