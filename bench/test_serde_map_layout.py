#!/usr/bin/env python3
"""Check Serde against changes to the private map and writer layouts."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def rotate_fields(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    declaration = "struct OwnedStrMap<V>:\n"
    start = source.index(declaration) + len(declaration)
    end = source.index("\n\n", start)
    fields = source[start:end].splitlines()
    if len(fields) < 2 or any(not field.startswith(" ") for field in fields):
        raise ValueError("expected a multiline owned map declaration")
    # The first field whose type depends on V need not hold the entries.
    group = fields.index(" _groups vec.Vec<_Group>")
    source = source[:start] + "\n".join(fields[group:] + fields[:group]) + source[end:]
    path.write_text(re.sub(r"\b_Group\b", "_Group<V>", source), encoding="utf-8")


def add_observer(path: Path) -> None:
    # A second status pointer must not double the depth charge per container.
    source = path.read_text(encoding="utf-8")
    fields = "struct JsonCheck: issue *JsonWrite,remaining uint"
    for target, replacement in (
        (fields, fields + ",observer *JsonWrite"),
        (" issue=JsonWrite.ok\n", " issue=JsonWrite.ok\n observer=JsonWrite.ok\n"),
        ("JsonCheck{&issue,_MAX_DEPTH}", "JsonCheck{&issue,_MAX_DEPTH,&observer}"),
    ):
        if source.count(target) != 1:
            raise ValueError(f"expected a single writer fragment {target!r}")
        source = source.replace(target, replacement)
    path.write_text(source, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    suites = [ROOT / "tests" / "qq" / name for name in (
        "owned_map_ordering.qq", "serde_owned_map.qq",
        "serde_owned_map_write_checked.qq", "serde_json_checked.qq", "json_view_sparse.qq",
    )]
    with tempfile.TemporaryDirectory(prefix="qq-serde-map-layout-") as tmp:
        std = Path(tmp) / "std"
        shutil.copytree(ROOT / "std", std, symlinks=True)
        rotate_fields(std / "owned_map.qq")
        add_observer(std / "serde.qq")
        child_env = dict(os.environ, QQ_STD=str(std))
        for cli, flags in ((args.qqc, []), (args.qq, ["--strict-borrows"])):
            subprocess.run(
                [str(cli.resolve()), "test", "--no-cache", "-t", "interp", *flags, *suites],
                cwd=tmp, env=child_env, check=True, timeout=30,
            )


if __name__ == "__main__":
    main()
