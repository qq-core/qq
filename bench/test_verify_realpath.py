#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Replay direct Linux receipts for path resolution and check the emitted programs."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS
from verify_receipts import build_probe, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
main() int uses io alloc:
 use resolved=fs.real_path(os.argv(1)) !_: return 2
 io.println(resolved.as_str())
 0
"""


def path_cases(root, visible=None):
    visible = root if visible is None else visible
    parent = Path("target dir")
    nested = parent / "nested"
    (root / nested).mkdir(parents=True)
    sample = nested / "input file"
    (root / sample).touch()
    (root / "relative link").symlink_to(nested)
    (root / "absolute link").symlink_to(visible / sample)
    (root / "chain").symlink_to("relative link/../nested/input file")
    (root / "dangling").symlink_to("relative link/missing")
    return (
        (".", visible),
        ("relative link/input file", visible / sample),
        ("absolute link", visible / sample),
        ("chain", visible / sample),
        ("relative link/..", visible / parent),
        ("missing", None),
        ("dangling", None),
    )


def check_paths(command, directory, cases):
    for path, expected in cases:
        completed = subprocess.run([*command, path], cwd=directory, capture_output=True, timeout=15)
        actual = completed.returncode, completed.stdout, completed.stderr
        wanted = (2, b"", b"") if expected is None else (0, os.fsencode(expected) + b"\n", b"")
        if actual != wanted:
            name = Path(command[-1]).name
            raise ValueError(f"{name} resolving {path!r} returned {actual!r}, expected {wanted!r}")


def without_procfs_runners(parser, root, directory, runners):
    unshare = shutil.which("unshare")
    if not unshare:
        parser.error("--without-procfs requires util-linux unshare and Linux user namespaces")
    prefix = (unshare, "--user", "--map-root-user", "--root", root, "--wd", directory, "--")
    isolated = {}
    for target, runner in runners.items():
        if not runner:
            isolated[target] = prefix
            continue
        emulator = f"qemu-{target.removesuffix('-linux')}-static"
        path = shutil.which(emulator)
        if not path:
            parser.error(f"--without-procfs requires {emulator}")
        shutil.copy2(path, root / emulator)
        isolated[target] = (*prefix, f"/{emulator}")
    return isolated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--without-procfs", action="store_true",
                        help="also run in an empty Linux root using unshare and static QEMU for cross targets")
    args = parser.parse_args()
    runners = {target: direct_runner(target, ROOT) for target in TARGETS}
    missing = [target for target, runner in runners.items() if runner is None]
    if missing:
        parser.error(f"execution is required on {', '.join(missing)}")
    qq = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-verify-realpath-") as tmp:
        work = Path(tmp).resolve()
        directory = work / "path cases"
        cases = path_cases(directory)
        if args.without_procfs:
            root = work / "without procfs"
            guest_dir = Path("/path cases")
            isolated_cases = path_cases(root / guest_dir.relative_to("/"), visible=guest_dir)
            isolated = without_procfs_runners(parser, root, guest_dir, runners)
        source = work / "realpath.qq"
        source.write_text(SOURCE, encoding="utf-8")
        probe = build_probe(qq, ROOT, work, settings, direct=runners["x86_64-linux"] == ())
        for target, runner in runners.items():
            for release in (False, True):
                profile = "release" if release else "dev"
                binary = work / f"{target}-{profile}"
                replay_receipt(qq, probe, target, source, binary, settings, release=release, cwd=ROOT)
                check_paths((*runner, binary), directory, cases)
                print(f"PASS {target} {profile} real_path receipt and {len(cases)} executions", flush=True)
                if args.without_procfs:
                    shutil.copy2(binary, root / binary.name)
                    command = (*isolated[target], Path("/") / binary.name)
                    check_paths(command, work, isolated_cases)
                    print(f"PASS {target} {profile} real_path without procfs, {len(isolated_cases)} executions",
                          flush=True)


if __name__ == "__main__":
    main()
