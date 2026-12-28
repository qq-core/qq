#!/usr/bin/env python3
"""Check invalidation when manifest context changes and source bytes stay fixed."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from test_mod_cache_check import ROOT, change, require_running_image


class Project:
    def __init__(self, path, compiler):
        self.path = path
        self.compiler = compiler
        self.cache = path / "cache"
        self.cache.mkdir(mode=0o700)
        self.settings = {"HOME": str(path), "QQ_STD": str(ROOT / "std"), "QQ_CACHE_DIR": str(self.cache)}

    def write(self, name, text):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        change(path, text)
        return path

    def check(self, fresh=False):
        args = [self.compiler, "check", "--json"]
        if fresh:
            args.append("--no-cache")
        r = subprocess.run([*args, "src/main.qq"], cwd=self.path, env=self.settings,
                           capture_output=True, timeout=30)
        return r.returncode, r.stdout, r.stderr

    def compare(self, diagnostic=None):
        fresh, cached = self.check(fresh=True), self.check()
        assert fresh == cached, ("whole-check marker present", fresh, cached)
        # Bypass the whole-check marker and try the same key against the graph.
        for marker in self.cache.rglob("*.ok"):
            marker.unlink()
        replay = self.check()
        assert fresh == replay, ("whole-check marker removed", fresh, replay)
        if diagnostic is None:
            assert fresh[0] == 0, fresh
        else:
            assert fresh[0] == 1 and not fresh[2], fresh
            assert [error["code"] for error in json.loads(fresh[1])["errors"]] == [diagnostic], fresh

    def records(self):
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes())
                for p in self.cache.rglob("*") if p.suffix in (".graph", ".qmi")}

    def prime(self):
        self.compare()
        saved = self.records()
        assert len(list(self.cache.rglob("*.ok"))) == 1, "whole-check marker was not populated"
        assert any(p.endswith(".graph") for p in saved), "checked cache was not populated"
        self.compare()
        assert self.records() == saved, "unchanged check rewrote checked records"
        return saved


def package_boundary(project):
    project.write("qq.toml", 'name="app"\nversion="1.0.0"\n')
    project.write("src/main.qq", "import sub/item\nmain() i32: item.value()\n")
    project.write("src/sub/item.qq", "pkg value() i32: 23\n")
    saved = project.prime()
    nested = project.write("src/sub/qq.toml", 'name="nested"\nversion="1.0.0"\n')
    project.compare("E113")
    assert project.records() == saved
    nested.unlink()
    project.compare()
    assert project.records() == saved


def manifest_binding(project):
    project.write("src/main.qq", "import left/pick as l\nimport side/pick as r\nimport pick as selected\n"
                  "main() i32: selected.value()+l.left()+r.right()\n")
    project.write("left/pick.qq", "value() i32: 31\nleft() i32: 1\n")
    project.write("side/pick.qq", "right() i32: 2\n")
    manifest = 'entry="src/main.qq"\nsrc="{}"\n'
    path = project.write("qq.toml", manifest.format("left"))
    before = path.stat()
    saved = project.prime()
    project.write("qq.toml", manifest.format("side"))
    after = path.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    project.compare("E108")
    assert project.records() == saved
    project.write("qq.toml", manifest.format("left"))
    project.compare()
    assert project.records() == saved


def main():
    if not __debug__:
        raise SystemExit("module cache tests require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not require_running_image():
        return
    for test in (package_boundary, manifest_binding):
        with tempfile.TemporaryDirectory(prefix="qq_cache_resolution_") as directory:
            test(Project(Path(directory).resolve(), args.qq.resolve()))
        print(f"PASS {test.__name__}", flush=True)


if __name__ == "__main__":
    main()
