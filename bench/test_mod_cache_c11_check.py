#!/usr/bin/env python3
"""Compare release C11 and native builds with and without checked replay."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from test_mod_cache_bundle import ROOT, require, same_stamp_edit


class Build:
    def __init__(self, root, qq, entry, target=()):
        self.root, self.qq, self.entry, self.target = root, qq, entry, target
        self.cache = root / "cache"
        self.out = root / ("program.c" if target else "program")
        self.settings = {"HOME": str(root), "TMPDIR": str(root), "QQ_STD": str(ROOT / "std"),
                         "PATH": "" if target else "/usr/bin:/bin", "QQ_CACHE_DIR": str(self.cache)}

    def run(self, args, **options):
        return subprocess.run(args, cwd=self.root, env=self.settings | options, capture_output=True, timeout=30)

    def build(self, cached=True, flags=()):
        self.out.unlink(missing_ok=True)
        proc = self.run([self.qq, "build", "--release", "-O2", *self.target, *flags, "-o", self.out, self.entry],
                        QQ_NO_CACHE="0" if cached else "1")
        if proc.returncode:
            require(not self.out.exists(), "build failure produced an output")
        return (proc.returncode, proc.stdout, proc.stderr), self.out.read_bytes() if self.out.exists() else None

    def compare(self, *, status=0, flags=()):
        records = self.records()
        fresh = self.build(False, flags)
        require(self.records() == records, "QQ_NO_CACHE changed checked records")
        cached = self.build(True, flags)
        require(cached == fresh and fresh[0][:2] == (status, b""), (cached[0], fresh[0], flags))
        if status == 0:
            require(not fresh[0][2] and fresh[1], (fresh[0], "missing artifact or unexpected diagnostic"))
        return fresh

    def records(self, pin=False):
        table = {}
        for path in self.cache.rglob("*"):
            if path.suffix in (".graph", ".qmi"):
                if pin:
                    os.utime(path, ns=(0, 0))
                stamp = path.stat()
                table[path] = (stamp.st_ino, stamp.st_mtime_ns)
        return table


def c11(root, qq):
    root.mkdir()
    trial = Build(root, qq, "main.qq", ("-t", "c11"))
    entry, provider = root / trial.entry, root / "core.qq"
    entry.write_text("/// Main\nimport core\nmain() uint:\n a uint[2]=[5,9]\n a[core.offset()-1]\n")
    provider.write_text("offset() uint:\n n=1\n n\n")
    _, cold = trial.compare()
    seed = trial.records(pin=True)
    require(len(seed) == 3 and sum(p.suffix == ".graph" for p in seed) == 1,
            "C11 build did not save its checked graph and both modules")
    require(trial.compare()[1] == cold and trial.records() == seed, "warm C11 build refreshed records or output")
    same_stamp_edit(provider, b"n=1", b"n=3")
    _, edited = trial.compare()
    require(edited != cold and trial.records() == seed, "C11 build did not replay the same-size scalar edit")
    same_stamp_edit(entry, b"/// Main", b"/// Root")
    require(trial.compare()[1] == edited and trial.records() == seed, "doc text displaced the C11 scalar edit")
    for flag in ("-g", "--profile", "--strip-traps"):
        trial.compare(flags=(flag,))
        require(trial.records() == seed, (flag, "C11 build changed checked records"))

    same_stamp_edit(provider, b"n=3", b"n=z")
    result, _ = trial.compare(status=1)
    require(b"E108" in result[2] and b"undefined identifier 'z'" in result[2], result)
    require(trial.records() == seed, "a rejected edit changed the checked generation")

    provider.write_text("struct Pair: a,b uint\nenum Mode: off on\nconst K=5\nwidth<T>() uint: T.size\n")
    entry.write_text("import core\nmain() uint:\n p=core.Pair{a=11 b=12}\n"
                     " p.a+core.Pair.size+(core.Mode.on as uint)+core.K+core.width<uint>()\n")
    _, before = trial.compare()
    for path, old, new in ((provider, "a,b uint", "c,a,b uint"), (provider, "off on", "on off"),
                           (provider, "K=5", "K=8"), (entry, "width<uint>", "width<byte>")):
        seed = trial.records(pin=True)
        path.write_text(path.read_text().replace(old, new))
        _, after = trial.compare()
        require(after != before and trial.records() != seed, (path, old, "checked graph did not rebuild"))
        before = after
    print("PASS C11 checked replay, scalar and invalid edits, and imported interface changes")


def mir(root, qq, target):
    root.mkdir()
    trial = Build(root, qq, "main.qq", ("-t", "c11") if target == "c11" else ())
    flags = ("--mir",) if target == "c11" else ("--mir", "-t", "native")
    provider = root / "core.qq"
    # Keep an unrelated error payload in the graph while the selected body stays scalar.
    (root / trial.entry).write_text("import core\nmain() int: core.add(3)\n"
                                    "probe(n uint) uint!bad(uint):\n n<2 else fail bad(n)\n n\n")
    provider.write_text("add(n int) int: n+4\n")
    _, first = trial.compare(flags=flags)
    seed = trial.records(pin=True)
    require(len(seed) == 3 and sum(p.suffix == ".graph" for p in seed) == 1,
            f"{target} MIR build did not save its checked graph and both modules")
    same_stamp_edit(provider, b"n+4", b"n+9")
    _, second = trial.compare(flags=flags)
    require(first != second and seed == trial.records(), f"{target} MIR edit did not reuse the checked graph")
    if target == "native":
        require(trial.run([trial.out]).returncode == 12, "native MIR build missed the new return value")
    same_stamp_edit(provider, b"n+9", b"n+4")
    require(trial.compare(flags=flags)[1] == first and trial.records() == seed, f"{target} MIR revert changed records")
    print(f"PASS {target} MIR checked replay, edit and revert")


def native(root, qq):
    (root / "src").mkdir(parents=True)
    trial = Build(root, qq, "src/main.qq")
    (root / "qq.toml").write_text('name="probe"\nversion="0.1.0"\n[link]\nc_sources=["provider.c"]\n')
    (root / trial.entry).write_text('extern "probe_value" probe_value() int uses io\n'
                                    "main() int uses io mem: probe_value()\n")
    source, header = root / "provider.c", root / "value.h"
    source.write_text('#include "value.h"\nlong probe_value(void) { return VALUE; }\n')
    header.write_text("enum { VALUE = 11 };\n")

    def executable(answer):
        _, image = trial.compare()
        app = trial.run([trial.out])
        require((app.returncode, app.stdout, app.stderr) == (answer, b"", b""), app)
        return image

    cold = executable(11)
    seed = trial.records(pin=True)
    require(len(seed) == 2 and sum(p.suffix == ".graph" for p in seed) == 1,
            "native build did not save the checked graph and module")
    same_stamp_edit(header, b"11", b"19")
    require(executable(19) != cold and trial.records() == seed, "header edit did not relink from the warm graph")
    header.write_text("#error expected_fixture_diagnostic\n")
    for cached in (False, True):
        result, _ = trial.build(cached)
        require(result[:2] == (1, b"") and b"error: expected_fixture_diagnostic" in result[2], result)
    require(trial.records() == seed, "a C diagnostic changed the checked generation")
    print("PASS native checked replay relinks current package headers and reports C errors")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP checked C11 cache test requires x86-64 Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_c11_checked_") as directory:
        root, qq = Path(directory).resolve(), args.qq.resolve()
        c11(root / "c11", qq)
        mir(root / "mir_c11", qq, "c11")
        if shutil.which("clang", path="/usr/bin:/bin"):
            native(root / "native", qq)
            mir(root / "mir_native", qq, "native")
        else:
            print("SKIP native build needs system Clang")


if __name__ == "__main__":
    main()
