#!/usr/bin/env python3
"""Keep Git metadata out of automatic semantic rename discovery."""

import argparse
import os
import tempfile
from pathlib import Path

from lsp_harness import ROOT, _apply_rename_plan, _rename, _rename_workspace, require


def check(qq, cache):
    declaration = "lookup() uint: 2\n"
    caller = "import helper\nf() uint: helper.lookup()\n"
    files = {
        "qq.toml": 'name="example"\nentry="src/helper.qq"\n',
        "src/helper.qq": declaration,
        "src/closed.qq": caller,
        "target/generated.qq": caller,
        "nested/.git-tools/ordinary.qq": caller,
        ".git/snapshot.qq": caller,
        f"nested/{'.Git' if os.name == 'nt' else '.git'}/snapshot.qq": caller,
    }
    with _rename_workspace(qq, cache, files) as (root, client):
        uri = (root / "src/helper.qq").as_uri()
        require(not client.edit("Open", declaration, 7, uri), "declaration must open cleanly")
        sources = {(root / name).as_uri(): files[name] for name in (
            "src/helper.qq", "src/closed.qq", "target/generated.qq", "nested/.git-tools/ordinary.qq",
        )}
        versions = {path: None for path in sources}
        versions[uri] = 7
        expected = {path: src.replace("lookup", "replacement") for path, src in sources.items()}
        for extra_git_file in (False, True):
            if extra_git_file:
                (root / ".git/large.qq").write_bytes(b"//" + b"x" * (1 << 20))
            reply = _rename(client, declaration, "lookup", "replacement", uri)
            changed = _apply_rename_plan(reply, sources, versions)
            require(changed == expected, changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_lsp_rename_discovery_") as temp:
        check(args.qq.resolve(), Path(temp) / "cache")
    print("rename ignores Git metadata and keeps ordinary callers")


if __name__ == "__main__":
    main()
