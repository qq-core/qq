#!/usr/bin/env python3
"""Run the Tree-sitter tests with a local CLI or the pinned Linux archive in a temporary checkout."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path("editors/tree-sitter-qq")


def install_linux_cli(archive: Path, binary: Path) -> None:
    # Cache compressed bytes only. Check the pin again on every restore before decompressing.
    digest = "7e2749220beb2aa6cfdde777b71539bd6dfbbcaf6ad5ecf5c2fe19eeeabb2c6e"
    url = "https://github.com/tree-sitter/tree-sitter/releases/download/v0.27.3/tree-sitter-linux-x64.gz"
    cached = archive.is_file()
    if not cached:
        subprocess.run([
            "curl", "--disable", "--fail", "--silent", "--show-error", "--location", "--max-time", "35",
            "--retry", "4", "--retry-delay", "3", "--retry-connrefused", "--proto", "=https", "--proto-redir", "=https",
            url, "--output", binary,
        ], check=True)
    data = (archive if cached else binary).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("Tree-sitter archive checksum mismatch")
    if not cached:
        archive.write_bytes(data)
    binary.write_bytes(gzip.decompress(data))
    binary.chmod(0o755)


def run(cli: Path, *, linux_archive: bool = False) -> None:
    source = ROOT / PACKAGE
    lock = json.loads((source / "package-lock.json").read_bytes())
    expected = lock["packages"]["node_modules/tree-sitter-cli"]["version"]
    output = subprocess.check_output(["git", "ls-files", "-z", "--", PACKAGE], cwd=ROOT)
    files = [Path(os.fsdecode(name)).relative_to(PACKAGE) for name in output.split(b"\0") if name]
    if not files or any((source / name).is_symlink() for name in files):
        raise SystemExit("Expected a tracked Tree-sitter package with no symbolic links")
    before = {name: (source / name).read_bytes() for name in files}

    with tempfile.TemporaryDirectory(prefix="qq-tree-sitter-") as directory:
        tmp = Path(directory)
        package = tmp / PACKAGE.name
        for name in files:
            dest = package / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, dest)

        tools = tmp / "tools"
        tools.mkdir()
        binary = tools / ("tree-sitter.exe" if os.name == "nt" else "tree-sitter")
        if linux_archive:
            install_linux_cli(cli, binary)
        else:
            shutil.copy2(cli, binary)
        version = subprocess.check_output([binary, "--version"], text=True, timeout=5).split()
        if version[:2] != ["tree-sitter", expected]:
            raise SystemExit(f"Expected tree-sitter {expected}, got {' '.join(version)}")

        settings = dict(
            os.environ,
            PATH=str(tools) + os.pathsep + os.environ.get("PATH", os.defpath),
            QQ_TREE_SITTER_CLI=str(binary),
            QQ_TREE_SITTER_SOURCE_ROOT=str(ROOT),
            TREE_SITTER_DIR=str(tmp / "config"),
            TREE_SITTER_LIBDIR=str(tmp / "tree-sitter-lib"),
            XDG_CACHE_HOME=str(tmp / "cache"),
            npm_config_cache=str(tmp / "npm-cache"),
        )
        subprocess.run(["npm", "--offline", "test"], cwd=package, env=settings,
                       check=True, timeout=210)
        if any((package / name).read_bytes() != content for name, content in before.items()):
            raise SystemExit("Tree-sitter generation changed a tracked package file")
    if any((source / name).read_bytes() != content for name, content in before.items()):
        raise SystemExit("Tree-sitter CI changed a file in the checkout")
    print("Tree-sitter grammar tests passed with the checkout unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path, help="path to the local CLI or its archive")
    parser.add_argument("--linux-x64-archive", action="store_true", help="use or fetch the pinned Linux x64 archive")
    args = parser.parse_args()
    run(args.cli.resolve(strict=not args.linux_x64_archive), linux_archive=args.linux_x64_archive)
