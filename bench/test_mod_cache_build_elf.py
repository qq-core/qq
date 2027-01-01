#!/usr/bin/env python3
"""Compare checked release builds on AArch64 and RISC-V Linux."""

import argparse
import os
from pathlib import Path
import platform
import subprocess
import tempfile

from direct_host import direct_runner, matches_target, verified_artifact
from test_mod_cache_build import change
from test_mod_cache_bundle import ROOT, require


PROVIDER = '''struct Pair: a,b uint
enum Mode: off on
const K=5
width<T>() uint: T.size
label() str: "ok"
'''
ENTRY = '''import core
main() uint:
 p=core.Pair{a=11 b=12}
 a uint[2]=[3,7]
 a[core.label().len-1]+p.a+core.Pair.size+(core.Mode.on as uint)+core.K+core.width<uint>()
'''
PAYLOAD_ENTRY = '''import core
main() uint: read(3) catch bad(t): 90+t.id
struct Issue: id uint
read(n uint) uint!bad(Issue):
 k=core.pick(n)
 k<2 else fail bad(Issue{k})
 70+k
'''


class Build:
    def __init__(self, root, qq, flags):
        self.flags = flags
        self.root, self.qq = root, qq
        self.main, self.core = root / "main.qq", root / "core.qq"
        self.cache, self.out, self.proof = root / "cache", root / "app", root / "receipt.json"
        self.settings = {"PATH": "", "HOME": str(root), "QQ_STD": str(ROOT / "std"),
                         "QQ_CACHE_DIR": str(self.cache)}

    def records(self, pin=False):
        paths = sorted(p for p in self.cache.rglob("*") if p.suffix in (".graph", ".qmi"))
        if pin:
            for p in paths:
                os.utime(p, ns=(0, 0))
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in paths}

    def executable(self, target, cache, status, trap, verify=False):
        settings = dict(self.settings, QQ_NO_CACHE="0" if cache else "1")
        self.out.unlink(missing_ok=True)
        self.proof.unlink(missing_ok=True)
        flags = ["--verify-output", "--receipt", self.proof] if verify else []
        result = subprocess.run([self.qq, "build", "--release", "-t", target, *self.flags, *flags,
                                 "-o", self.out, self.main.name], cwd=self.root, env=settings,
                                capture_output=True, timeout=30)
        require(result.returncode == 0 and not result.stdout and not result.stderr, result)
        image = self.out.read_bytes()
        require(matches_target(image, target), f"wrong ELF machine for {target}")
        if verify:
            verified_artifact(self.proof.read_bytes(), self.out, target, True)
        runner = direct_runner(target, ROOT)
        if runner is None:
            return image, None
        run = subprocess.run([*runner, self.out], cwd=self.root, env=settings, capture_output=True, timeout=30)
        require(run.returncode == status and trap in run.stderr, (target, run))
        return image, (run.returncode, run.stdout, run.stderr)

    def compare(self, target, status, trap=b""):
        fresh = self.executable(target, False, status, trap, verify=True)
        require(self.executable(target, True, status, trap) == fresh, f"different cached output for {target}")
        return fresh[0]

    def exercise(self, target):
        change(self.main, ENTRY)
        change(self.core, PROVIDER)
        previous = self.records(pin=True)
        original = self.compare(target, 48)
        pinned = self.records(pin=True)
        added = pinned.keys() - previous.keys()
        require(sum(p.suffix == ".graph" for p in added) == 1 and sum(p.suffix == ".qmi" for p in added) == 2,
                f"expected a separate {target} graph and two module records")
        require(previous.items() <= pinned.items(), f"{target} touched another target's records")
        require(self.compare(target, 48) == original and self.records() == pinned, "unchanged build replaced records")

        # The resize changes a caller's bounds result while retaining the checked types.
        change(self.core, PROVIDER.replace('"ok"', '"long"'))
        edited = self.compare(target, 1, b"qq trap 0x05 (bounds) at main.qq:5")
        require(edited != original and self.records() == pinned, "string resize did not reuse the original graph")
        change(self.core, PROVIDER)
        require(self.compare(target, 48) == original and self.records() == pinned, "revert changed the original graph")

        source = PROVIDER
        for old, new, status in (("a,b uint", "c,a,b uint", 56), ("off on", "on off", 55), ("K=5", "K=8", 58)):
            source = source.replace(old, new)
            change(self.core, source)
            self.compare(target, status)
            next_records = self.records(pin=True)
            require(pinned != next_records, f"{target} reused a changed interface")
            pinned = next_records
        change(self.main, ENTRY.replace("width<uint>", "width<byte>"))
        self.compare(target, 51)
        fresh = self.records()
        require(fresh != pinned and previous.items() <= fresh.items(), "generic edit affected the wrong target")

        graph, = [p for p in added if p.suffix == ".graph"]
        saved = graph.read_bytes()
        graph.write_bytes(saved[:-1])
        self.compare(target, 51)
        require(graph.read_bytes() == saved, "truncated graph was not repaired")

        # A scalar in another module can change whether a typed error is returned.
        change(self.main, PAYLOAD_ENTRY)
        change(self.core, "pick(n uint) uint: n&1\n")
        before = self.compare(target, 71)
        pinned = self.records(pin=True)
        change(self.core, "pick(n uint) uint: n&2\n")
        require(self.compare(target, 92) != before and self.records() == pinned,
                f"{target} replaced the checked graph after a scalar edit")

        branch = "pick(n uint) uint: if n==0: 0 elif n==3: 1 else: 2\n"
        change(self.core, branch)
        self.compare(target, 71)
        pinned = self.records(pin=True)
        for body, code in (("n==4: 1", 92), ("n==3: 3", 93)):
            change(self.core, branch.replace("n==3: 1", body))
            self.compare(target, code)
            require(self.records() == pinned, f"{target} replaced the graph after a branch edit")
        change(self.core, branch.replace("3: 1", "3: 11"))
        self.compare(target, 101)
        require(self.records() != pinned, f"{target} reused the graph after moving an inline else")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux":
        print("SKIP checked ELF builds require Linux cache support")
        return
    for flags in ((), ("--mir",)):
        with tempfile.TemporaryDirectory(prefix="qq_build_elf_") as directory:
            trial = Build(Path(directory).resolve(), args.qq.resolve(), flags)
            for target in ("aarch64-linux", "riscv64-linux"):
                trial.exercise(target)
                execution = " and execution" if direct_runner(target, ROOT) is not None else " (no execution runner)"
                print(f"PASS {target} {flags} cache, machine verification{execution}", flush=True)


if __name__ == "__main__":
    main()
