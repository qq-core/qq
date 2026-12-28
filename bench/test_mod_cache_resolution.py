#!/usr/bin/env python3
"""Check invalidation when import or SDK resolution context changes."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


class Project:
    def __init__(self, path, compiler):
        self.path = path
        self.compiler = compiler
        self.entry = "src/main.qq"
        self.cache = path / "cache"
        self.cache.mkdir(mode=0o700)
        self.settings = {"HOME": str(path), "QQ_STD": str(ROOT / "std"), "QQ_CACHE_DIR": str(self.cache)}

    def write(self, name, text, *, times=None):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if times is not None:
            os.utime(path, ns=times)
        return path

    def check(self, fresh=False):
        args = [self.compiler, "check", "--json"]
        if fresh:
            args.append("--no-cache")
        r = subprocess.run([*args, self.entry], cwd=self.path, env=self.settings,
                           capture_output=True, timeout=30)
        return r.returncode, r.stdout, r.stderr

    def compare(self, diagnostic=None):
        fresh, cached = self.check(fresh=True), self.check()
        # Bypass the whole-check marker and try the same key against the graph.
        for marker in self.cache.rglob("*.ok"):
            marker.unlink()
        replay = self.check()
        if (cached, replay) != (fresh, fresh):
            raise AssertionError({"--no-cache": fresh, "marker present": cached, "marker removed": replay})
        if diagnostic is None:
            if fresh[0] != 0:
                raise AssertionError(fresh)
        else:
            if fresh[0] != 1 or fresh[2]:
                raise AssertionError(fresh)
            if [error["code"] for error in json.loads(fresh[1])["errors"]] != [diagnostic]:
                raise AssertionError(fresh)
        return fresh

    def records(self):
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes())
                for p in self.cache.rglob("*") if p.suffix in (".graph", ".qmi")}

    def prime(self):
        self.compare()
        saved = self.records()
        if len(list(self.cache.rglob("*.ok"))) != 1:
            raise AssertionError("expected one whole-check marker")
        if not any(p.endswith(".graph") for p in saved):
            raise AssertionError("checked cache was not populated")
        self.compare()
        if self.records() != saved:
            raise AssertionError("unchanged check rewrote checked records")
        return saved


def package_boundary(project):
    project.write("qq.toml", 'name="app"\nversion="1.0.0"\n')
    project.write("src/main.qq", "import sub/item\nmain() i32: item.value()\n")
    project.write("src/sub/item.qq", "pkg value() i32: 23\n")
    saved = project.prime()
    nested = project.write("src/sub/qq.toml", 'name="nested"\nversion="1.0.0"\n')
    project.compare("E113")
    if project.records() != saved:
        raise AssertionError("checked records changed")
    nested.unlink()
    project.compare()
    if project.records() != saved:
        raise AssertionError("checked records changed")


def manifest_binding(project):
    project.write("src/main.qq", "import left/pick as l\nimport side/pick as r\nimport pick as selected\n"
                  "main() i32: selected.value()+l.left()+r.right()\n")
    project.write("left/pick.qq", "value() i32: 31\nleft() i32: 1\n")
    project.write("side/pick.qq", "right() i32: 2\n")
    manifest = 'entry="src/main.qq"\nsrc="{}"\n'
    path = project.write("qq.toml", manifest.format("left"))
    before = path.stat()
    timestamps = before.st_atime_ns, before.st_mtime_ns
    saved = project.prime()
    project.write("qq.toml", manifest.format("side"), times=timestamps)
    after = path.stat()
    if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
        raise AssertionError("manifest edit changed the size or mtime")
    project.compare("E108")
    if project.records() != saved:
        raise AssertionError("checked records changed")
    project.write("qq.toml", manifest.format("left"), times=timestamps)
    project.compare()
    if project.records() != saved:
        raise AssertionError("checked records changed")


def sdk_fallback(project):
    image = project.path / "image/nested/bin/qq"
    image.parent.mkdir(parents=True)
    shutil.copy2(project.compiler, image)
    project.compiler = image
    project.write("qq.toml", 'entry="src/main.qq"\nsrc="src"\nstd="sdk"\n')
    # An absolute entry gives both modes identical path spellings in the graph.
    project.entry = project.write("src/main.qq", "pick(v Vec<uint>) uint: 7\nmain() uint: 7\n")
    sdk = project.write("sdk/vec.qq", "struct Vec<T>: n T\n").parent
    project.settings["QQ_STD"] = str(sdk)
    saved = project.prime()
    if sum(name.endswith(".qmi") for name in saved) != 2:
        raise AssertionError("expected checked records for the entry and Vec module")

    del project.settings["QQ_STD"]
    error = project.compare("E102")
    if b"SDK fallback in use" not in error[1]:
        raise AssertionError(error)
    if project.records() != saved or any(project.cache.rglob("*.ok")):
        raise AssertionError("failed SDK lookup published a checked record or marker")

    project.settings["QQ_STD"] = str(sdk)
    project.compare()
    if project.records() != saved:
        raise AssertionError("checked records changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not Path("/proc/self/exe").is_symlink():
        print("SKIP checked cache replay requires /proc/self/exe", flush=True)
        return
    for test in (package_boundary, manifest_binding, sdk_fallback):
        with tempfile.TemporaryDirectory(prefix="qq_cache_resolution_") as directory:
            test(Project(Path(directory).resolve(), args.qq.resolve()))
        print(f"PASS {test.__name__}", flush=True)


if __name__ == "__main__":
    main()
