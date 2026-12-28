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

test "guest argument count": assert(os.argc()==0)
test "guest first argument": assert(os.argv(0)=="")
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
    names = {"guest argument count", "guest first argument"}
    for target, flags in (("wasm32", []), ("web", []), ("wasm32", ["--trace"])):
        proc = subprocess.run(
            [qq, "test", "--no-cache", "--json", "-t", target, *flags, source],
            cwd=root, env=settings, capture_output=True, timeout=60,
        )
        label = f"{target} test" + (" with trace" if flags else "")
        if proc.returncode:
            raise AssertionError(f"{label}: {proc}")
        report = json.loads(proc.stdout)
        if (report["total"], report["passed"], {case["name"] for case in report["cases"]}) != (2, 2, names):
            raise AssertionError(f"{label}: {report}")
        print(f"PASS {label} receives no launcher arguments")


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
