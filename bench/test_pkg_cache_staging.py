#!/usr/bin/env python3
"""Check that private cache staging fits paths the final snapshot can use."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'version = "1.0.0"\n'
SOURCE = "value() int: 17\n"
MARKER = b"cache snapshot contents\n"


def check(ok, detail):
    if not ok:
        raise AssertionError(detail)


def path_size(path):
    return len(path.encode("utf-16-le")) // 2


class Case:
    def __init__(self, root, args):
        self.root = root
        self.tool = [str(args.qq.resolve())]
        self.work, self.registry, self.checkout = [root / part for part in ("app", "registry", "units")]
        self.lock = self.work / "qq.lock"
        self.manifest = self.work / "qq.toml"
        self.wine = args.wine is not None
        for path in self.work, self.checkout / "detour", self.registry / "index":
            path.mkdir(parents=True)
        self.manifest.write_text(
            'name = "app"\n[deps]\nunits = { path = "../units" }\n', encoding="ascii")
        (self.checkout / "qq.toml").write_text('name = "units"\n' + VERSION, encoding="ascii")
        (self.checkout / "lib.qq").write_text(SOURCE, encoding="ascii")
        (self.checkout / "detour/a").write_bytes(MARKER)
        (self.work / "main.qq").write_text("import units\nmain() int: units.value()\n", encoding="ascii")
        self.settings = dict(os.environ, QQ_HOME=self.path(root / "home"),
                             QQ_CACHE_DIR=self.path(root / "checks"), QQ_STD=self.path(ROOT / "std"),
                             QQ_REGISTRY=self.registry.as_uri())
        if self.wine:
            self.tool.insert(0, str(args.wine.resolve()))
            self.settings.update(WINEDEBUG="-all", WINEPREFIX=str(args.wine_prefix.resolve()),
                                 QQ_REGISTRY="file:///" + self.path(self.registry))
        self.manifest_bytes = self.manifest.read_bytes()

    def path(self, local):
        return "Z:" + local.as_posix() if self.wine else str(local)

    def run(self, cwd, *args, code=0):
        proc = subprocess.run([*self.tool, *args], cwd=cwd, env=self.settings,
                              capture_output=True, text=True, timeout=45)
        stderr = proc.stderr.splitlines()
        if self.wine:
            # A shared wineserver can print this when a previous client exits.
            stderr = [line for line in stderr if not re.fullmatch(
                r"wine client error:[0-9a-f]+: sendmsg: Socket operation on non-socket", line
            )]
        check(proc.returncode == code and not stderr, (args, code, proc))
        return proc.stdout

    def digest(self):
        tree = hashlib.sha256(b"qq-tree-v1\n")
        for file in sorted(path for path in self.checkout.rglob("*") if path.is_file()):
            name = file.relative_to(self.checkout).as_posix().encode()
            data = file.read_bytes()
            for item in (name, data):
                tree.update(len(item).to_bytes(8, "little"))
                tree.update(item)
        return tree.hexdigest()

    def replay(self, length):
        if length:
            width = length - path_size(self.path(self.root)) - 1
            check(1 < width < 256, "Use --temp-dir to place the fixture under a shorter path")
            cache = self.root / ("c" * width)
            check(path_size(self.path(cache)) == length, cache)
        else:
            cache = self.root / "cache"
        self.settings["QQ_CACHE"] = self.path(cache)
        pin = self.digest()
        output = self.run(self.work, "sync", "--json")
        check(json.loads(output) == dict(ok=True, n=1, cached=0, fetched=1), output)
        before = self.lock.read_bytes()
        rows = tomllib.loads(before.decode())["pkg"]
        check(len(rows) == 1 and rows[0]["name"] == "units" and rows[0]["sha256"] == pin, rows)
        kept = cache / "sha256" / pin
        check(list(kept.parent.iterdir()) == [kept], "Cache contains a staging directory")
        check((kept / "detour/a").read_bytes() == MARKER, kept)
        cached = self.run(self.work, "sync", "--locked", "--json")
        check(json.loads(cached) == dict(ok=True, n=1, cached=1, fetched=0), cached)
        check(self.lock.read_bytes() == before and self.manifest.read_bytes() == self.manifest_bytes,
              "Locked sync changed the input")
        check(self.run(self.work, "run", "-t", "interp", "main.qq", code=17) == "", "Output from interp")
        print(f"PASS cache root length {path_size(self.path(cache))} and exact pin {pin[:12]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--temp-dir", type=Path, help="parent directory for short fixture paths")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--wine-prefix", type=Path)
    parser.add_argument("--length", type=int, action="append")
    args = parser.parse_args()
    if (args.wine is None) != (args.wine_prefix is None):
        parser.error("--wine and --wine-prefix must be specified together")
    for length in args.length or (0, 126, 166):
        with tempfile.TemporaryDirectory(dir=args.temp_dir, prefix="qq-cache-") as temp:
            Case(Path(temp).resolve(), args).replay(length)


if __name__ == "__main__":
    main()
