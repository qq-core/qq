"""An isolated file registry and lock checks shared by package tests."""
import json
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V = "1.0.0"


def run(qq, args, app, env):
    return subprocess.run([str(qq), *args, "--json"], cwd=app, env=env,
                          text=True, capture_output=True, timeout=30, check=False)


def manifest(name, version, deps, extra=""):
    text = f'name = "{name}"\nversion = "{version}"\n' + extra
    if deps:
        text += "[deps]\n" + "".join(f'{key} = "{req}"\n' for key, req in deps.items())
    return text


def package(registry, name, version=V, deps=(), **requires):
    root = registry / "pkgs" / f"{name}-{version}"
    root.mkdir(parents=True)
    (root / "qq.toml").write_text(manifest(name, version, requires))
    (root / "lib.qq").write_text("value() int: 1\n")
    with (registry / "index" / f"{name}.toml").open("a") as idx:
        idx.write(f'[[version]]\nnum = "{version}"\nsource = "dir:pkgs/{name}-{version}"\n')
        idx.write(f'deps = {json.dumps(deps)}\n\n')


class Project:
    def __init__(self, base, qq, qqc):
        self.base, self.qq, self.qqc = base, qq, qqc
        self.registry = base / "registry"
        (self.registry / "index").mkdir(parents=True)
        for version in ("1.9.0", "1.8.0", "1.5.0", V):
            package(self.registry, "common", version)

    def select(self, app="app", **deps):
        # Each fresh client has its own package cache and home.
        self.app = self.base / app
        (self.app / "src").mkdir(parents=True, exist_ok=True)
        self.lock, self.doc = self.app / "qq.lock", self.app / "qq.toml"
        self.doc.write_text(manifest("app", "0.1.0", deps, 'entry = "src/main.qq"\n'))
        imports = "".join(f"import {name}\n" for name in deps)
        body = " + ".join(f"{name}.value()" for name in deps)
        (self.app / "src/main.qq").write_text(f"{imports}main() int: {body}\n")
        self.cache = self.app / "cache"
        self.config = {
            "HOME": str(self.app), "QQ_HOME": str(self.app / "home"), "TMPDIR": str(self.base),
            "QQ_CACHE": str(self.cache), "QQ_CACHE_DIR": str(self.app / "checks"),
            "QQ_STD": str(ROOT / "std"), "QQ_REGISTRY": self.registry.as_uri(),
        }

    def snapshot(self):
        return [(p.stat().st_mtime_ns, p.read_bytes()) if p.exists() else None for p in (self.doc, self.lock)]

    def query(self, *args, tool=None, ok=True):
        result = run(tool or self.qq, args, self.app, self.config)
        if result.stderr or result.returncode != int(not ok):
            raise AssertionError((self.doc.read_text(), result))
        row = json.loads(result.stdout)
        flag = "dry" if ok and "--dry-run" in args else "ok"
        if row.get(flag) is not ok:
            raise AssertionError(row)
        return row

    def cmd(self, *args, fail="", tool=None):
        before = self.snapshot()
        row = self.query(*args, tool=tool, ok=not fail)
        if args[0] == "sync":
            if fail and row["err"] != fail:
                raise AssertionError((fail, row))
            if not fail and "--locked" in args and row["fetched"] != 0:
                raise AssertionError(row)
        elif fail and fail not in row["errors"][0]["msg"]:
            raise AssertionError((fail, row))
        readonly = args != ("sync",) and args[0] not in ("add", "tidy")
        if (fail or readonly) and before != self.snapshot():
            raise AssertionError((args, "rewrote manifest or lock"))

    def sync(self, **expected):
        self.cmd("sync")
        self.expect_lock(**expected)

    def sync_checked(self, **expected):
        self.sync(**expected)
        self.check()

    def expect_lock(self, **expected):
        text = self.lock.read_text()
        rows = [(pkg["name"], pkg["version"]) for pkg in tomllib.loads(text).get("pkg", [])]
        if len(rows) != len(expected) or dict(rows) != expected:
            raise AssertionError((self.doc.read_text(), expected, rows))
        self.cmd("sync", "--locked")

    def stable_tidy(self, fresh=False):
        lock = self.lock.read_bytes()
        if fresh:
            self.lock.unlink()
        self.query("tidy")
        if self.lock.read_bytes() != lock:
            raise AssertionError("tidy changed the fresh minimum")

    def check(self, fail=""):
        for tool in self.qq, self.qqc:
            self.cmd("check", tool=tool, fail=fail)
