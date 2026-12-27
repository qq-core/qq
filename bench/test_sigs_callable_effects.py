#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep effects on the correct callable when printing generic signatures."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


CASES = {
    "outer": ("Fn() (Fn() uint) uses io", "Fn() (Fn() uint) uses io"),
    "inner": ("Fn() (Fn() uint uses io)", "Fn() Fn() uint uses io"),
    "both": ("Fn() (Fn() uint uses mem) uses io", "Fn() (Fn() uint uses mem) uses io"),
    "outer_wrapped": ("Fn() ([2]fn() ?Fn() uint) uses io", "Fn() ([2]fn() ?Fn() uint) uses io"),
    "inner_wrapped": ("Fn() [2]fn() ?Fn() uint uses io", "Fn() [2]fn() ?Fn() uint uses io"),
    "owned_outer": ("OwnedFn() (fn() uint) uses io", "OwnedFn() (fn() uint) uses io"),
    "fallible_inner": ("Fn() (?fn() uint!inner(uint)) uses io",
                       "Fn() (?fn() uint!inner(uint)) uses io"),
    "pure": ("Fn() (Fn() uint)", "Fn() Fn() uint"),
    "scalar": ("Fn() uint uses io", "Fn() uint uses io"),
}


def run(compiler, root, source, *flags):
    proc = subprocess.run([compiler, "sigs", "--no-std", *flags, source], cwd=root,
                          capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0 and not proc.stderr, (compiler, flags, proc)
    return proc.stdout


def verify(compiler, root):
    def sig(name, label):
        return f"{name}<T>(f {label}, x T) uint"

    source = root / "callbacks.qq"
    source.write_text("".join(f"{sig(name, label)}: sizeof(T)\n"
                              for name, (label, _) in CASES.items()), encoding="utf-8")
    want = {name: label for name, (_, label) in CASES.items()}
    rendered = tuple(sig(name, label) for name, label in want.items())
    for flags in ((), ("--no-deps",)):
        rows = run(compiler, root, source.name, *flags).splitlines()[1:]
        assert tuple(rows) == rendered, (compiler, flags, rows, rendered)
        replay = root / "roundtrip.qq"
        replay.write_text("".join(f"{row}: sizeof(T)\n" for row in rows), encoding="utf-8")
        for path in (source, replay):
            [module] = json.loads(run(compiler, root, path.name, "--json", *flags))["modules"]
            actual = {fn["name"]: fn["params"][0]["ty"] for fn in module["fns"]}
            assert actual == want, (compiler, flags, path, actual, want)
    print(f"{compiler.name}: {len(CASES)} callable types in both signature modes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, required=True)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--std", type=Path, default=Path("std"))
    args = parser.parse_args()
    if not __debug__:
        parser.error("requires Python assertions")
    os.environ["QQ_STD"] = str(args.std.resolve())
    os.environ["QQ_NO_CACHE"] = "1"
    with tempfile.TemporaryDirectory(prefix="qq_sigs_callables_") as tmp:
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            verify(compiler, Path(tmp))


if __name__ == "__main__":
    main()
