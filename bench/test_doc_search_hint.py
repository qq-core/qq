#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Follow a missing SDK symbol's search hint to an exact card."""

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from seed_fixture import ROOT, seed_copy


def check(exe, root, sdk):
    def run(*args):
        return subprocess.run([exe, *args], cwd=root, env=dict(os.environ, QQ_STD=str(sdk)),
                              capture_output=True, text=True, timeout=8)

    marker = "Use `qq find "

    for flags in ((), ("--compact",)):
        for query, name, docs in (("read_blob", "read_all", "Reads an entire blob"),
                                  ("lock_range", "Reader.try_lock_range", "Locks part of the file"),
                                  ("multicast_join", "Socket.join_multicast", "Joins a multicast group")):
            missing = run("doc", *flags, f"std/file_ops.{query}")
            line = next((s for s in missing.stderr.splitlines() if s.startswith(marker)), "")
            if missing.returncode != 2 or missing.stdout or not line:
                raise AssertionError(missing)
            command = shlex.split(line.split("`")[1])
            if command != ["qq", "find", "std/file_ops " + query.replace("_", " ")]:
                raise AssertionError(command)
            found = run(*command[1:], "--json")
            if found.returncode or found.stderr:
                raise AssertionError(found)
            rows = json.loads(found.stdout)
            if [(row["mod"], row["name"]) for row in rows] != [("file_ops", name)]:
                raise AssertionError(rows)
            card = run("doc", *flags, f"std/{rows[0]['mod']}.{rows[0]['name']}")
            if card.returncode or card.stderr or docs not in card.stdout:
                raise AssertionError(card)

        missing = run("doc", *flags, "std/file_ops.read_wombat")
        if missing.returncode != 2 or missing.stdout or marker in missing.stderr:
            raise AssertionError(missing)
        browse = shlex.split(missing.stderr.split("`")[1])
        if browse != ["qq", "doc", "--compact", "std/file_ops"]:
            raise AssertionError(browse)
        card = run(*browse[1:])
        if card.returncode or card.stderr or "read_all" not in card.stdout:
            raise AssertionError(card)

        typo = run("doc", *flags, "std/file_ops.read_al")
        if typo.returncode != 2 or marker in typo.stderr or "Did you mean std/file_ops.read_all?" not in typo.stderr:
            raise AssertionError(typo)
        method = run("doc", *flags, "std/file_ops.scan_page")
        if (
            method.returncode != 2
            or marker in method.stderr
            or "Did you mean std/file_ops.Reader.scan_page?" not in method.stderr
        ):
            raise AssertionError(method)
        for selector in (
            "file_ops._read_blob", "file_ops.read__blob", "file_ops.read_blob_",
            "file_ops.read_blob$tail", "file_ops.unknown", "_private_ops.read_blob",
        ):
            invalid = run("doc", *flags, f"std/{selector}")
            if invalid.returncode != 2 or invalid.stdout or marker in invalid.stderr:
                raise AssertionError(invalid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with TemporaryDirectory() as storage:
        root = Path(storage)
        sdk = root / "std"
        sdk.mkdir()
        source = "/// Reads an entire blob.\nread_all() uint: 0\n"
        source += ("struct Reader: page uint\n/// Locks part of the file.\n"
                   "Reader.try_lock_range() uint: page\n")
        for name in ("other", "_private_ops"):
            (sdk / f"{name}.qq").write_text(source, encoding="utf-8")
        model = ("Reader.scan_page() uint: page\n"
                 "_read_blob() uint: 1\npkg read_doc_blob() uint: 2\n")
        (sdk / "wire.qq").write_text("struct Socket: group uint\n/// Joins a multicast group.\n"
                                     "Socket.join_multicast() uint: group\n", encoding="utf-8")
        (sdk / "file_ops.qq").write_text("pub import std/wire: Socket\n" + source + model, encoding="utf-8")
        qq = args.qq.resolve()
        for exe in (qq, seed_copy(root, args.qqc.resolve(), forward_to=qq)):
            check(exe, root, sdk)
    print("SDK symbol search hint checks passed")


if __name__ == "__main__":
    main()
