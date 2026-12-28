#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep effects on the correct callable when printing generic signatures."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from query_session import session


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


def check_serve_aliases(qq, root, std):
    entry = root / "main.qq"
    entry.write_text("import faults: Read\nread(cb Fn() uint!Read) uint!Read: cb()?\n", encoding="utf-8")
    alias = root / "faults.qq"
    alias.write_text("type Read=eof|bad(uint)\n", encoding="utf-8")
    with session(qq, root, entry.name, std=std) as query:
        def compare(contract):
            fresh = query("s", fresh=True)
            if fresh["out"].count(f"!{contract}") != 2 or "type Read" in fresh["out"]:
                raise AssertionError(fresh)
            live = query("s")
            if live != fresh:
                raise AssertionError((live, fresh))

        compare("bad(uint)|eof")
        checked = query("c")
        if checked.get("ok") is not True:
            raise AssertionError(checked)
        compare("bad(uint)|eof")
        original = alias.stat()
        alias.write_text("type Read=cut|err(uint)\n", encoding="utf-8")
        os.utime(alias, ns=(original.st_atime_ns, original.st_mtime_ns))
        compare("cut|err(uint)")
        alias.write_text("type Read=)\n", encoding="utf-8")
        compare("Read")
        alias.unlink()
        compare("Read")
        alias.write_text("type Read=eof|bad(uint)\n", encoding="utf-8")
        compare("bad(uint)|eof")

    # A check can load callable syntax outside the signature roots.
    entry.write_text("import faults: Read\ntype Local=eof|bad(uint)\n"
                     "read() uint!Read: 0\nlocal() uint!Local: 0\n", encoding="utf-8")
    alias.write_text("type Read=eof|bad(uint)\nwith_cb(cb Fn() uint!Read) uint!Read: cb()?\n",
                     encoding="utf-8")
    with session(qq, root, entry.name, std=std) as query:
        fresh = query("s", fresh=True)
        checked = query("c")
        live = query("s")
        if checked.get("ok") is not True or live != fresh:
            raise AssertionError((checked, live, fresh))
        if "read() uint!Read" not in live["out"] or "local() uint!Local" not in live["out"]:
            raise AssertionError(live)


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
        root = Path(tmp)
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            verify(compiler, root)
        check_serve_aliases(args.qq.resolve(), root, args.std.resolve())


if __name__ == "__main__":
    main()
