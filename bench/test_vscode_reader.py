#!/usr/bin/env python3
"""Run the VS Code reading-mode suite against the current selfhost view Wasm."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNNER = "\n".join([
    "const fs = require('node:fs')",
    "const { checkReader } = require('./test')",
    "checkReader(fs.readFileSync(process.argv[1])).catch(err => {",
    "  console.error(err)",
    "  process.exit(1)",
    "})",
])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-vscode-reader-") as tmp:
        work = Path(tmp).resolve()
        out_dir = work / "reader"
        settings = dict(
            os.environ,
            QQ_STD=str(ROOT / "std"),
            QQ_CACHE_DIR=str(work / "cache"),
        )
        subprocess.run(
            [args.qq.resolve(), "build", "-t", "web", "-o", out_dir, ROOT / "selfhost/src/view.qq"],
            cwd=work,
            env=settings,
            check=True,
            timeout=90,
        )
        wasm = out_dir / "app.wasm"
        if not wasm.is_file():
            raise RuntimeError(f"missing reader wasm output at {wasm}")
        subprocess.run(
            [args.node, "-e", RUNNER, wasm],
            cwd=ROOT / "editors/vscode",
            check=True,
            timeout=60,
        )
    print("VS Code reader suite passed")


if __name__ == "__main__":
    main()
