#!/usr/bin/env python3
"""Check compiler output through a symlinked directory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
NATIVE = {
    ("Linux", "x86_64"): "x86_64-linux",
    ("Linux", "aarch64"): "aarch64-linux",
    ("Linux", "riscv64"): "riscv64-linux",
    ("Darwin", "arm64"): "aarch64-macos",
}


def check_executable(run, source, real, linked, target):
    receipt_dir = real / "receipts"
    receipt_dir.mkdir()
    receipt_link = real / "linked receipts"
    receipt_link.symlink_to(receipt_dir, target_is_directory=True)
    binary = real / "app"
    for output, report in ((binary, receipt_link / "first.json"),
                           (linked / "app", receipt_dir / "second.json")):
        run("build", "--release", "--verify-output", "-t", target, "--receipt", report, "-o", output, source)
        receipt = json.loads(report.read_bytes())
        if not receipt["backend_verified"] or receipt["artifact_sha256"] != hashlib.sha256(output.read_bytes()).hexdigest():
            raise RuntimeError("receipt does not describe the emitted executable")
        if not output.stat().st_mode & stat.S_IXUSR:
            raise RuntimeError("direct output lost its execute permission")
        subprocess.run([output], check=True, timeout=10)


def check_outputs(compiler, root):
    real = root / "real tmp"
    work = real / "nested"
    work.mkdir(parents=True)
    linked = root / "linked tmp"
    linked.symlink_to(work, target_is_directory=True)
    source = root / "main.qq"
    source.write_text("main() int: 0\n", encoding="utf-8")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), TMPDIR=str(linked))

    def run(*args, expected=0):
        cmd = [str(compiler), *map(str, args)]
        result = subprocess.run(cmd, cwd=root, env=settings, umask=0o022, capture_output=True, timeout=60)
        if result.returncode != expected:
            raise RuntimeError(f"{cmd}: exit {result.returncode}, expected {expected}\n{result.stderr!r}")

    def build(path, *, expected=0):
        run("build", "-t", "c11", "-o", path, source, expected=expected)

    baseline = work / "baseline.c"
    build(baseline)
    payload = baseline.read_bytes()
    if not payload:
        raise RuntimeError("compiler produced an empty C output")

    target = work / "output.c"
    build(linked / target.name)
    if target.read_bytes() != payload or stat.S_IMODE(target.stat().st_mode) != 0o644:
        raise RuntimeError("new output changed bytes or mode through the linked parent")
    build(linked / target.name)
    if target.read_bytes() != payload or stat.S_IMODE(target.stat().st_mode) != 0o600:
        raise RuntimeError("replacement changed bytes or private mode through the linked parent")

    build(linked / ".." / "parent.c")
    if (real / "parent.c").read_bytes() != payload or (root / "parent.c").exists():
        raise RuntimeError("dot-dot was resolved before following the parent link")

    sentinel = root / "preserve"
    sentinel.write_bytes(b"leave this file unchanged")
    leaf = work / "leaf.c"
    leaf.symlink_to(sentinel)
    build(linked / leaf.name)
    if leaf.is_symlink() or leaf.read_bytes() != payload or sentinel.read_bytes() != b"leave this file unchanged":
        raise RuntimeError("atomic output followed the final symlink")

    build(linked / "missing" / "output.c", expected=1)
    build(f"{linked}/trailing/", expected=1)
    if (work / "missing").exists() or (work / "trailing").exists():
        raise RuntimeError("an invalid destination created output")

    report = work / "api.html"
    run("doc", "--html", "--no-deps", "--no-std", "-o", linked / report.name, source)
    if b"<html" not in report.read_bytes():
        raise RuntimeError("HTML report was not published through the linked parent")

    target = NATIVE.get((platform.system(), platform.machine()))
    if target:
        check_executable(run, source, real, linked, target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "posix":
        print("SKIP linked parent check requires POSIX symlinks")
        return
    with tempfile.TemporaryDirectory(prefix="qq-cli-output-") as tmp:
        check_outputs(args.qq.resolve(), Path(tmp).resolve())
    print("PASS CLI output preserves destinations and modes through linked parents")


if __name__ == "__main__":
    main()
