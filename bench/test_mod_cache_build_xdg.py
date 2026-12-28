#!/usr/bin/env python3
"""Check that opting in through XDG enables checked cache replay in direct builds."""

import argparse
import os
from pathlib import Path
import platform
import subprocess
import tempfile

from test_mod_cache_bundle import ROOT, require, same_stamp_edit


def exercise(qq, root):
    entry = root / "main.qq"
    core = root / "core.qq"
    out = root / "app"
    entry.write_text("import core\nmain() uint: core.offset()\n", encoding="utf-8")
    core.write_text('offset() uint:\n n=0\n if "on"=="on": n=1\n n\n', encoding="utf-8")
    settings = {"PATH": "", "HOME": str(root), "QQ_STD": str(ROOT / "std")}
    explicit = root / "explicit"
    xdg = root / "xdg"
    xdg_cache = xdg / "qq/check_cache"

    def build(answer, **options):
        out.unlink(missing_ok=True)
        options = settings | options
        result = subprocess.run([qq, "build", "--release", "-t", "x86_64-linux", "-o", out, entry.name],
                                cwd=root, env=options, capture_output=True, timeout=30)
        require((result.returncode, result.stdout, result.stderr) == (0, b"", b""), result)
        app = subprocess.run([out], cwd=root, env=options, capture_output=True, timeout=30)
        require((app.returncode, app.stdout, app.stderr) == (answer, b"", b""), app)
        return out.read_bytes()

    def records(directory, pin=False):
        rows = {}
        for path in directory.rglob("*"):
            if path.suffix in (".graph", ".qmi"):
                if pin:
                    os.utime(path, ns=(0, 0))
                stat = path.stat()
                rows[path.relative_to(directory)] = (stat.st_ino, stat.st_mtime_ns)
        return rows

    cold = build(1, QQ_CACHE_DIR=str(explicit), XDG_CACHE_HOME=str(xdg))
    expected = records(explicit, pin=True)
    require(len(expected) == 3 and sum(path.suffix == ".graph" for path in expected) == 1 and not xdg.exists(),
            "expected QQ_CACHE_DIR to hold the checked graph and both module records")
    require(build(1, XDG_CACHE_HOME=str(xdg)) == cold, "XDG build changed the executable")
    seed = records(xdg_cache, pin=True)
    require(seed.keys() == expected.keys(), "expected a checked graph and two module records in the XDG cache")
    same_stamp_edit(core, b'"on"=="on"', b'"no"=="on"')
    edited = build(0, XDG_CACHE_HOME=str(xdg))
    require(records(xdg_cache) == seed and records(explicit) == expected,
            "edited build did not replay XDG records in isolation")
    require(build(0, XDG_CACHE_HOME=str(xdg), QQ_NO_CACHE="1") == edited and records(xdg_cache) == seed,
            "uncached build changed the executable or the existing XDG records")
    disabled = root / "disabled-xdg"
    require(build(0, XDG_CACHE_HOME=str(disabled), QQ_NO_CACHE="1") == edited and not disabled.exists(),
            "expected QQ_NO_CACHE to skip XDG records and preserve the result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP direct build cache test requires x86-64 Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_build_xdg_") as directory:
        exercise(args.qq.resolve(), Path(directory).resolve())
    print("PASS checked build XDG cache selection and replay")


if __name__ == "__main__":
    main()
