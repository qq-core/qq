#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep dependency functions out of a project's unused function report."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(qq, qqc, root):
    app = root / "app"
    config = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CACHE=str(root / "cache"),
                  QQ_HOME=str(root / "home"), QQ_CACHE_DIR=str(root / "build"))
    files = {
        "app/qq.toml": 'name="app"\n[deps]\nstone={path="../stone"}\n',
        "app/src/main.qq": "import local\nmain() int: local.call()\napi() int: local.callback()\n",
        "app/src/local.qq": "import stone\ncall() int: stone.answer()\ncallback() int: 5\n",
        "stone/qq.toml": 'name="stone"\n[deps]\nleaf={path="../leaf"}\n',
        "stone/src/lib.qq": "import leaf\nanswer() int: leaf.get()\nspare() int: 1\n",
        "leaf/qq.toml": 'name="leaf"\n',
        "leaf/src/lib.qq": "get() int: 0\nextra() int: 2\n",
    }
    for name, source in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(source, encoding="utf-8")

    def run(driver, *args):
        r = subprocess.run([driver, *args], cwd=app, env=config, text=True, capture_output=True, timeout=30)
        if r.returncode:
            raise AssertionError((args, r.returncode, r.stdout[:200], r.stderr[:200]))
        return r.stdout

    run(qq, "sync", "--json")
    saved = (app / "qq.lock").read_bytes()
    project = {"main.api", "local.callback"}
    deps = {"stone.spare", "leaf.extra"}

    def report(driver, expected, *flags):
        result = run(driver, "check", *flags, "src/main.qq")
        text = json.loads(result).get("dead", "") if "--json" in flags else result
        words = text.split()
        if (not expected and words) or (expected and
                (words[:1] != [f"dead({len(expected)}):"] or set(words[1:]) != expected)):
            raise AssertionError((driver.name, flags, expected, text))

    for driver in (qq, qqc):
        for flags in ((), ("--json",)):
            report(driver, project, *flags, "--dead")
            report(driver, deps | project, *flags, "--dead-deps")
            report(driver, set(), *flags, "--dead", "--export", "api")
            report(driver, deps, *flags, "--dead-deps", "--dead", "--export", "api")
    if (app / "qq.lock").read_bytes() != saved:
        raise AssertionError("check changed the lock")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(args.qq.resolve(), args.qqc.resolve(), Path(tmp))
    print("PASS project and dependency dead functions with both drivers")


if __name__ == "__main__":
    main()
