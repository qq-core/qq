#!/usr/bin/env python3
"""Run owned-map Serde tests after reordering the map's private fields."""

import argparse
import os
from pathlib import Path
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
    path.write_text(source[:start] + "\n".join(fields[1:] + fields[:1]) + source[end:], encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    suites = [ROOT / "tests" / "qq" / name for name in (
        "owned_map_ordering.qq", "serde_owned_map.qq", "serde_owned_map_write_checked.qq",
    )]
    with tempfile.TemporaryDirectory(prefix="qq-serde-map-layout-") as tmp:
        std = Path(tmp) / "std"
        shutil.copytree(ROOT / "std", std, symlinks=True)
        rotate_fields(std / "owned_map.qq")
        child_env = dict(os.environ, QQ_STD=str(std))
        for cli, flags in ((args.qqc, []), (args.qq, ["--strict-borrows"])):
            subprocess.run(
                [str(cli.resolve()), "test", "--no-cache", "-t", "interp", *flags, *suites],
                cwd=tmp, env=child_env, check=True, timeout=30,
            )


if __name__ == "__main__":
    main()
