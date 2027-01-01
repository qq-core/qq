#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise package documentation with local dependencies and an isolated SDK."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def check(qq, root):
    app = root / "app"
    sdk = root / "sdk"
    files = {
        "sdk/alpha.qq": "sdk_choice() int: 6\n",
        "sdk/emberTools.qq": "glow() int: 4\n",
        "sdk/ember.qq": "spark() int: 5\n",
        "app/qq.toml": 'name="app"\n[deps]\nalpha={path="../alpha"}\nopal={path="opal"}\n',
        "app/src/main.qq": "import opal\nmain() int: opal.answer()\n",
        "alpha/qq.toml": 'name="alpha"\n[deps]\nquartz={path="../quartz"}\n',
        "alpha/src/lib.qq": "other() int: 9\n",
        "app/opal/qq.toml": 'name="opal"\n[deps]\nquartz={path="../../quartz"}\n',
        "app/opal/src/lib.qq": "import opal/tools\n/// Count stones.\nanswer() int: tools.helper()\n_hidden() int: 0\n",
        "app/opal/src/tools.qq": """import quartz
pkg helper() int: quartz.number()
scale(x int) int: helper()*x
struct Tray: size uint
enum Color: Blue Red
const COUNT=7
""",
        "quartz/qq.toml": 'name="quartz"\n',
        "quartz/src/lib.qq": "number() int: 42\n",
    }
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    cache = root / "cache"
    settings = dict(os.environ, QQ_CACHE=str(cache), QQ_HOME=str(root / "home"),
                    QQ_STD=str(sdk), QQ_CACHE_DIR=str(root / "build"))

    def run(*args, status=0, cwd=app):
        result = subprocess.run([qq, *args], cwd=cwd, env=settings, capture_output=True, text=True, timeout=20)
        if result.returncode != status:
            raise AssertionError((args, result.returncode, result.stdout[:250], result.stderr[:250]))
        return result.stdout

    def doc(args, *present, absent=(), status=0):
        text = run("doc", *args.split(), status=status)
        if any(p not in text for p in present) or any(p in text for p in absent):
            raise AssertionError((args, text[:500]))

    if json.loads(run("sync", "--json"))["n"] != 3:
        raise AssertionError("expected two packages and their shared dependency")
    lock = app / "qq.lock"
    saved = lock.read_bytes()
    # As for imports, a locked package wins over a bare SDK alias.
    for mode in ("", "--compact "):
        doc(mode + "alpha", "other() int", absent=("sdk_choice",))
        doc(mode + "std/alpha", "sdk_choice() int", absent=("other(",))
        doc(mode + "ember", "spark() int")
        doc(mode + "emberTools", "glow() int")
    doc("alpha.other", "other() int")
    # Package imports do not turn a missing filename into a local module query.
    (app / "ember.qq").write_text("mine() int: 8\n", encoding="utf-8")
    doc("ember", "spark() int", absent=("mine(",))
    doc("ember.spark", status=1)
    doc("ember.qq", "mine() int", absent=("spark(",))
    doc("opal", "answer() int", "Count stones.", absent=("_hidden", "scale(", "number("))
    doc("--deps opal", "scale(x int) int", "number() int")
    doc("--compact opal/tools.scale", "scale(x int) int", absent=("helper()",))
    doc("opal/tools.Tray.size opal/tools.Color.Blue opal/tools.COUNT", "Tray.size uint", "Color.Blue", "COUNT")
    doc("opal._hidden", status=2)
    doc("opal/tools.helper", status=2)
    for other, signature in (("std/ember.spark", "spark() int"), ("opal/src/lib.qq", "answer() int")):
        for pair in ((other, "opal.answer"), ("opal.answer", other)):
            doc(" ".join(pair), signature, "Count stones.")

    # An explicit SDK selector must not become the project root.
    for args in ("app/src/main.qq opal.answer", "opal.answer app/src/main.qq",
                 "std/ember.spark app/src/main.qq opal.answer"):
        text = run("doc", *args.split(), cwd=root)
        if "Count stones." not in text or "main() int" not in text:
            raise AssertionError((args, text[:500]))

    # A workspace manifest does not own the member's dependency declarations.
    (root / "qq.toml").write_text('[workspace]\nmembers=["app"]\n', encoding="utf-8")
    workspace_lock = root / "qq.lock"
    run("sync", "--json")
    workspace_snapshot = workspace_lock.read_bytes()
    text = run("doc", "app/src/main.qq", "opal.answer", cwd=root)
    if "Count stones." not in text or workspace_lock.read_bytes() != workspace_snapshot:
        raise AssertionError(text[:500])
    workspace_lock.unlink()
    (root / "qq.toml").unlink()

    # A literal file takes precedence over the same spelling as a member selector.
    prefix = app / "alpha"
    prefix.write_text("local_marker() int: 1\n", encoding="utf-8")
    doc("alpha.other", "other() int", absent=("local_marker()",))
    for pair in ("alpha alpha.other", "alpha.other alpha"):
        doc(pair, "local_marker() int", "other() int")
    prefix.unlink()
    literal = app / "opal.answer"
    literal.write_text("local_marker() int: 1\n", encoding="utf-8")
    doc("opal.answer", "local_marker()", absent=("Count stones.",))
    literal.unlink()
    source = app / "opal/src/lib.qq"
    source.write_text(files["app/opal/src/lib.qq"].replace("Count stones.", "Live edit."), encoding="utf-8")
    doc("opal.answer", "Live edit.", absent=("Count stones.",))

    # A selected second parent makes the shared package available through its live path.
    (root / "alpha").rename(root / "offline")
    if cache.exists():
        cache.rename(root / "saved")
    doc("quartz.number", status=1)
    for pair in ("quartz.number opal.answer", "opal.answer quartz.number"):
        doc(pair, "number() int", "Live edit.")
    for pair in ("src/main.qq quartz.number", "quartz.number src/main.qq"):
        doc(pair, "number() int", "main() int")
    for roots in ("src/main.qq ../quartz/src/lib.qq quartz.number",
                  "quartz.number ../quartz/src/lib.qq src/main.qq"):
        doc(roots, "number() int", "main() int")
    if lock.read_bytes() != saved:
        raise AssertionError("documentation changed the lock")
    lock.unlink()
    doc("opal.answer", status=1)
    if lock.exists():
        raise AssertionError("documentation created a lock")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(args.qq.resolve(), Path(tmp))
    print("PASS package documentation, exact members, aliases and live paths")


if __name__ == "__main__":
    main()
