#!/usr/bin/env python3
"""Run cached Linux executable builds against fresh checking and emission."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from test_mod_cache_check import ROOT, change


PROVIDER = 'offset() uint:\n n=0\n if "on"=="on": n=1\n n\n'
ENTRY = "import core\nmain() uint: core.offset()\n"


class Build:
    def __init__(self, root, compiler):
        self.root, self.compiler = root, compiler
        self.main, self.core = root / "main.qq", root / "core.qq"
        self.cache, self.out = root / "cache", root / "app"
        self.settings = {"PATH": "", "HOME": str(root), "QQ_STD": str(ROOT / "std"),
                         "QQ_CACHE_DIR": str(self.cache)}
        change(self.main, ENTRY)
        change(self.core, PROVIDER)

    def call(self, command, settings):
        return subprocess.run(command, cwd=self.root, env=settings, capture_output=True, timeout=30)

    def build(self, enabled, *flags):
        self.out.unlink(missing_ok=True)
        settings = dict(self.settings, QQ_NO_CACHE="0" if enabled else "1")
        result = self.call([self.compiler, "build", "--release", "-t", "x86_64-linux", *flags,
                            "-o", self.out, self.main.name], settings)
        build = result.returncode, result.stdout, result.stderr
        if result.returncode:
            assert not self.out.exists()
            return build, None, None
        run = self.call([self.out], settings)
        return build, self.out.read_bytes(), (run.returncode, run.stdout, run.stderr)

    def compare(self, *flags, status=0, exit_code=None, trap=None):
        fresh, cached = self.build(False, *flags), self.build(True, *flags)
        assert fresh[0] == cached[0] and fresh[0][0] == status, (fresh[0], cached[0])
        assert fresh[1] == cached[1], "different executable bytes after replay"
        assert fresh[2] == cached[2], (fresh[2], cached[2])
        if exit_code is not None:
            assert fresh[2][0] == exit_code, fresh[2]
        if trap is not None:
            assert trap in fresh[2][2], fresh[2]
        return cached

    def records(self, pin=False):
        paths = sorted(p for p in self.cache.rglob("*") if p.suffix in (".graph", ".qmi"))
        if pin:
            for p in paths:
                os.utime(p, ns=(0, 0))
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in paths}

    def replay(self):
        # An unchecked stale return summary would elide the consumer's bounds check.
        change(self.main, "import core\nmain() uint:\n a uint[2]=[5,9]\n a[core.offset()-1]\n")
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        assert len(seed) == 3, "expected a graph and two module records"
        self.compare(exit_code=5)
        assert self.records() == seed, "unchanged build refreshed its records"
        change(self.core, PROVIDER.replace('"on"=="on"', '"no"=="on"'))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:4")
        assert self.records() == seed, "edited build did not replay the checked records"

    def fallback(self):
        self.compare(exit_code=1)
        seed = self.records(pin=True)
        change(self.core, PROVIDER.replace("n=1", "n=2"))
        self.compare(exit_code=2)
        numeric = self.records(pin=True)
        assert numeric.keys() == seed.keys() and numeric != seed
        change(self.core, PROVIDER.replace("n=1", "n=z"))
        result, _, _ = self.compare(status=1)
        assert b"E108" in result[2] and b"undefined identifier 'z'" in result[2], result
        assert self.records() == numeric, "failed checking changed the prior cache generation"
        change(self.core, 'offset() uint: "two".len\n')
        self.compare(exit_code=3)
        seed = self.records(pin=True)
        change(self.core, 'offset() uint: "four".len\n')
        self.compare(exit_code=4)
        assert self.records() != seed

    def source_sites(self):
        change(self.main, "import core\nmain() uint: core.offset()\n")
        source = "offset() uint:\n assert(false)\n 1\n"
        change(self.core, source)
        self.compare(exit_code=1, trap=b"qq trap 0x01 (assert) at core.qq:2")
        seed = self.records(pin=True)
        change(self.core, source.replace(" assert", "\n assert"))
        result = self.compare(exit_code=1, trap=b"qq trap 0x01 (assert) at core.qq:3")
        assert self.records() != seed, "a source location edit reused the old native snapshot"
        assert self.build(False, "--verify-output") == result

    def aggregate_helper_order(self):
        # The edited comparison can change which synthesized helper is allocated first.
        change(self.main, """import core
main() uint uses io:
 n=os.argc()
 a=core.A{lo=n}
 b=core.A{lo=1}
 c=core.B{lo=n hi=n+1}
 d=core.B{lo=1 hi=3}
 (if core.step(a,b,c,d): 1 else: 2)+(if core.hold(a,b,c,d): 4 else: 8)
""")
        source = """struct A: lo uint
struct B: lo,hi uint
step(a,b A,c,d B) bool: a==b
hold(a,b A,c,d B) bool:
 q=a==b
 r=c==d
 q!=r
"""
        change(self.core, source)
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        assert sum(path.suffix == ".graph" for path in seed) == 1
        assert sum(path.suffix == ".qmi" for path in seed) >= 2
        self.compare(exit_code=5)
        assert self.records() == seed
        change(self.core, source.replace("bool: a==b", "bool: c==d"))
        result = self.compare(exit_code=6)
        assert self.records() != seed, "changed helper order reused the checked generation"
        assert self.build(False, "--verify-output") == result

    def implicit_callers(self):
        change(self.main, "main() uint:\n a uint[2]=[5,9]\n a[core.offset()-1]\n")
        self.compare(exit_code=5)
        seed = self.records(pin=True)
        assert len(seed) == 3
        change(self.core, PROVIDER.replace('"on"=="on"', '"no"=="on"'))
        self.compare(exit_code=1, trap=b"qq trap 0x05 (bounds) at main.qq:3")
        assert self.records() == seed

    def interfaces(self):
        entry = ("import core\nmain() uint:\n p=core.Pair{a=11 b=12}\n"
                 " p.a+core.Pair.size+(core.Mode.on as uint)+core.K+core.width<uint>()\n")
        core = "struct Pair: a,b uint\nenum Mode: off on\nconst K=5\nwidth<T>() uint: T.size\n"
        change(self.main, entry)
        change(self.core, core)
        self.compare(exit_code=41)
        updates = (("a,b uint", "c,a,b uint", 49), ("off on", "on off", 48), ("K=5", "K=8", 51))
        for old, new, answer in updates:
            records = self.records(pin=True)
            core = core.replace(old, new)
            change(self.core, core)
            self.compare(exit_code=answer)
            assert self.records() != records
        records = self.records(pin=True)
        change(self.main, entry.replace("width<uint>", "width<byte>"))
        self.compare(exit_code=44)
        assert self.records() != records

    def damaged(self):
        self.compare(exit_code=1)
        original = {p: p.read_bytes() for p in self.records()}
        assert len(original) == 3
        for path, contents in original.items():
            path.write_bytes(contents[: len(contents) // 2])
            self.compare(exit_code=1)
            assert path.read_bytes() == contents, f"damaged {path.suffix} survived fallback"
        second = self.root / "second"
        self.settings["QQ_CACHE_DIR"] = str(second)
        self.compare(exit_code=1)
        assert {p.relative_to(self.cache): data for p, data in original.items()} == {
            p.relative_to(second): p.read_bytes() for p in second.rglob("*") if p.is_file()
        }, "cold checked records were not deterministic"

    def image_and_flags(self):
        compiler = self.root / "qq"
        shutil.copy2(self.compiler, compiler)
        self.compiler = compiler
        with compiler.open("ab") as stream:
            stream.write(b"0")
        self.compare(exit_code=1)
        seed = self.records(pin=True)
        stamp = compiler.stat()
        with compiler.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"1")
        os.utime(compiler, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.compare(exit_code=1)
        next_image = self.records(pin=True)
        assert len(next_image) == 2 * len(seed) and seed.items() <= next_image.items()
        self.compare("--unchecked", exit_code=1)
        flags = self.records()
        assert len(flags) == 3 * len(seed) and next_image.items() <= flags.items()
        for bypass in ("-g", "--strip-traps", "--warn-leaks", "--profile"):
            self.compare(bypass, exit_code=1)
            assert self.records() == flags, f"{bypass} did not bypass the cache"

        opted_in = self.build(True)
        self.settings.pop("QQ_CACHE_DIR")
        assert self.build(True) == opted_in
        assert not (self.root / ".cache").exists(), "build used the default check cache without opting in"


def main():
    if not __debug__:
        raise SystemExit("module cache tests require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP direct build cache test requires x86-64 Linux")
        return
    for case in ("replay", "fallback", "source_sites", "aggregate_helper_order", "implicit_callers",
                 "interfaces", "damaged", "image_and_flags"):
        with tempfile.TemporaryDirectory(prefix="qq_build_modules_") as directory:
            trial = Build(Path(directory).resolve(), args.qq.resolve())
            getattr(trial, case)()
            print(f"PASS {case}", flush=True)


if __name__ == "__main__":
    main()
