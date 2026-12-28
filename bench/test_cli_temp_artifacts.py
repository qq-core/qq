#!/usr/bin/env python3
"""Check compiled run artifact isolation, argument forwarding and cleanup."""

import argparse
import os
from pathlib import Path
import select
import shutil
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
import std/io
import std/os

main() int uses io:
 io.println(os.argv(0))
 gate byte[1]
 read=io.read_stdin_bytes(gate[..]) !_: return 73
 if read!=1||os.argc()!=3||os.argv(1)!="spaced argument"||os.argv(2)!="": return 74
 io.println("arguments preserved")
 7
"""


def check_run(qq, root, tmp, settings, target, debug=False):
    cmd = [qq, "run", "-t", target, *(["-g"] if debug else []), "main.qq", "--", "spaced argument", ""]
    wasm = target == "wasm32"
    with subprocess.Popen(cmd, cwd=root, env=settings, umask=0, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            if not select.select([proc.stdout], [], [], 45)[0]:
                raise AssertionError(f"{target}: no program path before timeout")
            line = proc.stdout.readline()
            if not line:
                _, err = proc.communicate(timeout=5)
                raise AssertionError(f"{target}: child did not report its path: {err!r}")
            image = Path(os.fsdecode(line.rstrip(b"\n")))
            directory = image.parent
            if directory.parent != tmp or stat.S_IMODE(directory.stat().st_mode) != 0o700:
                raise AssertionError(f"{target}: expected a private directory under {tmp}, got {directory}")
            if not image.is_file():
                raise AssertionError(f"{target}: missing live program {image}")
            if set(tmp.iterdir()) != {directory}:
                raise AssertionError(f"{target}: unexpected sibling artifacts in {tmp}")
            if wasm and len(list(directory.glob("*.cjs"))) != 1:
                raise AssertionError(f"{target}: expected one live runner next to {image}")
            if debug:
                dwarf = directory / f"{image.name}.dSYM" / "Contents/Resources/DWARF" / image.name
                if not dwarf.is_file():
                    raise AssertionError(f"{target}: debug symbols are missing from {dwarf}")
            out, err = proc.communicate(b"\n", timeout=15)
        finally:
            if proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    if (proc.returncode, out, err) != (7, b"arguments preserved\n", b""):
        raise AssertionError(f"{target}: exit {proc.returncode}, stdout {out!r}, stderr {err!r}")
    check_empty(tmp, target)
    print(f"PASS {target}{' debug' if debug else ''} private run artifacts and child status")


def check_empty(tmp, label):
    leftover = list(tmp.iterdir())
    if leftover:
        raise AssertionError(f"{label}: temporary files remain: {leftover}")


def check_failure(qq, root, tmp, settings, reason, source):
    proc = subprocess.run([qq, "run", "-t", "native", source], cwd=root, env=settings,
                          umask=0, capture_output=True, timeout=45)
    if proc.returncode != 1 or proc.stdout or reason not in proc.stderr:
        raise AssertionError(f"wrong run failure for {source}: {proc}")
    check_empty(tmp, source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    if os.name != "posix":
        print("SKIP private directory mode check requires POSIX")
        return

    with tempfile.TemporaryDirectory(prefix="qq-cli-temp-") as directory:
        root = Path(directory).resolve()
        tmp = root / "real temporary Ω"
        tmp.mkdir(mode=0o777)
        tmp.chmod(0o1777)
        (root / "linked tmp").symlink_to(tmp, target_is_directory=True)
        (root / "main.qq").write_text(SOURCE, encoding="utf-8")
        (root / "no_main.qq").write_text("answer() int: 42\n", encoding="utf-8")
        qq, sdk = args.qq.resolve(), str(args.std.resolve())
        settings = dict(os.environ, QQ_STD=sdk, TMPDIR="linked tmp", QQ_NO_CACHE="1")
        check_run(qq, root, tmp, settings, "native")
        if sys.platform == "darwin":
            check_run(qq, root, tmp, settings, "native", debug=True)
        if shutil.which("node"):
            check_run(qq, root, tmp, settings, "wasm32")
        else:
            print("SKIP Node.js is unavailable")
        check_failure(qq, root, tmp, settings, b"no `main()` function found", "no_main.qq")
        unavailable = dict(settings, TMPDIR="missing tmp")
        check_failure(qq, root, tmp, unavailable, b"cannot create temporary directory", "main.qq")
        print("PASS run cleans up after compile failure and reports temp directory failure")


if __name__ == "__main__":
    main()
