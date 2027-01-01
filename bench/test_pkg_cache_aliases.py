#!/usr/bin/env python3
"""Replay two declared package names that share one cached source tree."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0"
LEFT = f'name = "app"\n[deps]\nleft = "{VERSION}"\n'
SHARED = f'name = "shared"\nversion = "{VERSION}"\n'
VALUE = "value() i32: 7\n"


def snapshot(path):
    return path.read_bytes(), path.stat().st_mtime_ns


def check_snapshot(path, expected):
    actual = snapshot(path)
    if actual != expected:
        raise AssertionError((path, expected, actual))


class Project:
    def __init__(self, root):
        self.root = root
        self.registry, self.workspace, self.cache = (root / name for name in ("registry", "workspace", "cache"))
        self.app = self.workspace / "app"
        (self.app / "src").mkdir(parents=True)
        (self.registry / "index").mkdir(parents=True)
        (self.workspace / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
        self.main = self.app / "src/main.qq"
        self.manifest, self.lock = self.app / "qq.toml", self.workspace / "qq.lock"
        self.vendor = self.workspace / "vendor"
        self.checks = root / "checks"
        self.config = dict(HOME=str(root), TMPDIR=str(root), QQ_HOME=str(root / "home"),
                           QQ_CACHE=str(self.cache), QQ_CACHE_DIR=str(self.checks), QQ_STD=str(ROOT / "std"),
                           QQ_REGISTRY=self.registry.as_uri())
        if os.name == "nt":
            self.config["SystemRoot"] = os.environ["SystemRoot"]

    def release(self, name, code, manifest=SHARED):
        release = self.registry / name
        (release / "src").mkdir(parents=True)
        (release / "qq.toml").write_text(manifest)
        (release / "src/lib.qq").write_text(code)
        (self.registry / "index" / f"{name}.toml").write_text(
            f'[[version]]\nnum = "{VERSION}"\nsource = "dir:{name}"\n'
        )

    def run(self, compiler, *args, workspace=False):
        return subprocess.run([compiler, *args], cwd=self.workspace if workspace else self.app,
                              env=self.config, text=True, capture_output=True, timeout=30)

    def package(self, compiler, *args, count, workspace=False):
        result = self.run(compiler, *args, "--json", workspace=workspace)
        if result.returncode != 0 or result.stderr:
            raise AssertionError(result)
        report = json.loads(result.stdout)
        if not report["ok"] or report["n"] != count:
            raise AssertionError(report)
        return report


def editor_reset(qq, p, source):
    from lsp_harness import Client, stdio_process

    p.main.write_text(source)
    local, virtual = p.main.as_uri(), "untitled:alias-scope.qq"
    with stdio_process([qq, "lsp"], cwd=p.app, env=p.config) as proc:
        client = Client(proc)
        client.call("initialize", {})
        client.send("initialized", {})
        if diagnostics := client.edit("Open", source, 1, local):
            raise AssertionError(diagnostics)
        diagnostics = client.edit("Open", "main() i32!right.Missing: 0\n", 1, virtual)
        if [(d["code"], d["message"]) for d in diagnostics] != [
            ("E108", "unknown module 'right' in error set")
        ]:
            raise AssertionError(diagnostics)
        if diagnostics := client.edit("Close", uri=virtual):
            raise AssertionError(diagnostics)
        if diagnostics := client.edit("Save", v=1, uri=local):
            raise AssertionError(diagnostics)
        reply = client.call("shutdown", None)
        if reply is not None:
            raise AssertionError(("shutdown reply", reply))
        client.send("exit", None)


def aliases(qq, qqc, p):
    p.manifest.write_text(LEFT + f'right = "{VERSION}"\n')
    value = "main() i32: left.value()+right.value()\n"
    p.main.write_text(value)
    code = VALUE + ("mut _value i32 = 0\n"
                    "set_value(n i32) uses state: _value = n\n"
                    "current() i32 uses state: _value\n")
    for name in ("left", "right"):
        p.release(name, code)

    failures = []

    def expect(label, source, code):
        p.main.write_text(source)
        for compiler in (qq, qqc):
            result = p.run(compiler, "run", "-t", "interp")
            if result.returncode != code or result.stdout or result.stderr:
                failures.append(f"{compiler.name} {label} expected exit {code}, got {result.returncode}\n"
                                f"{result.stdout}{result.stderr}")

    declared = snapshot(p.manifest)
    p.package(qq, "sync", count=2)
    pinned = snapshot(p.lock)
    trees = list((p.cache / "sha256").iterdir())
    if len(trees) != 1 or not trees[0].is_dir():
        raise AssertionError(trees)
    p.package(qq, "vendor", count=2, workspace=True)
    offline_vendor = p.vendor.rename(p.root / "offline-vendor")
    p.registry.rename(p.root / "offline-registry")

    report = p.package(qq, "sync", "--locked", count=2)
    if report["cached"] != 2 or report["fetched"] != 0:
        raise AssertionError(report)
    for name in ("left", "right"):
        expect(f"offline cache implicit {name}", f"main() i32: {name}.value()\n", 7)
    imports = "import left\nimport right\n"
    expect("offline cache explicit aliases", imports + value, 14)
    expect("offline cache implicit aliases", value, 14)
    # Separate selectors can resolve to the same cached module.
    for pair in (("left.value", "right.current"), ("right.current", "left.value")):
        result = p.run(qq, "doc", *pair)
        missing = any(sig not in result.stdout for sig in ("value() i32", "current() i32"))
        if result.returncode or result.stderr or missing:
            raise AssertionError(result)
    # Both cache names must continue to reach the same module state.
    state = "main() i32 uses state:\n left.set_value(23)\n right.current()\n"
    expect("offline cache explicit shared state", imports + state, 23)
    expect("offline cache implicit shared state", state, 23)
    check_snapshot(p.manifest, declared)
    check_snapshot(p.lock, pinned)
    if os.name != "nt" and not failures:
        editor_reset(qq, p, value)

    offline_vendor.rename(p.vendor)
    p.cache.rename(p.root / "offline-cache")
    for name in ("left", "right"):
        if not (p.vendor / name).is_dir():
            raise AssertionError(("missing vendor directory", name))
    expect("offline vendor implicit aliases", value, 14)
    check_snapshot(p.manifest, declared)
    check_snapshot(p.lock, pinned)
    if p.cache.exists():
        raise AssertionError(("offline replay created a cache", p.cache))
    if failures:
        raise AssertionError("\n".join(failures))


def cache_toggle(qq, qqc, p):
    for name in ("left", "right"):
        p.release(name, VALUE)
    p.release("bridge", "import right\nvalue() i32: right.value()\n",
              f'name = "bridge"\nversion = "{VERSION}"\n[deps]\nright = "{VERSION}"\n')
    p.manifest.write_text(LEFT + f'right = "{VERSION}"\nbridge = "{VERSION}"\n')
    # Loading left explicitly keeps it as the shared module's primary name.
    body = "import bridge\nimport left\nmain() i32: right.value()+bridge.value()+left.value()+1\n"
    p.main.write_text(body)
    p.package(qq, "sync", count=3)
    p.registry.rename(p.root / "offline-registry")
    pinned, source = snapshot(p.lock), snapshot(p.main)
    trees = list((p.cache / "sha256").iterdir())
    if len(trees) != 2:
        raise AssertionError(trees)
    failures = []

    def check(compiler, label, *flags, hidden=False):
        result = p.run(compiler, "check", "--json", *flags)
        row = json.loads(result.stdout)
        errors = row.get("errors", [])
        expected = (len(errors) == 1 and errors[0]["code"] == "E108"
                    and "'right'" in errors[0]["msg"] and Path(errors[0]["file"]).name == "main.qq") if hidden else not errors
        if result.returncode != int(hidden) or row["ok"] == hidden or result.stderr or not expected:
            failures.append(f"{compiler.name} {label} expected {'E108 for right' if hidden else 'clean check'}, "
                            f"got exit {result.returncode}\n{result.stdout}{result.stderr}")
            return None
        return row

    def checked_records(checks):
        return {path: path.stat().st_mtime_ns for ext in ("graph", "qmi") for path in checks.rglob(f"*.{ext}")}

    on_linux = sys.platform.startswith("linux")
    for stage, compiler in (("selfhost", qq), ("stage0", qqc)):
        checks = p.checks / stage
        p.config["QQ_CACHE_DIR"] = str(checks)
        # As a lock-only pin, bridge stays visible even when the app's own
        # right lookup is hidden. Its explicit import still mounts right.
        p.manifest.write_text(LEFT)
        warm = check(compiler, "visible alias before cache toggle")
        markers = list(checks.rglob("*.ok"))
        if warm is not None and on_linux and len(markers) != 1:
            raise AssertionError((compiler, markers))
        if markers:
            marker, = markers
            os.utime(marker, ns=(0, 0))
            replay = check(compiler, "warm visible alias")
            if replay != warm:
                raise AssertionError((compiler, warm, replay, failures))
            if marker.stat().st_mtime_ns != 0:
                raise AssertionError(("check cache marker was rewritten", marker))

        # Selfhost requires /proc/self/exe to enable these caches.
        has_checked_cache = stage == "selfhost" and on_linux and warm is not None
        if has_checked_cache:
            records = checked_records(checks)
            if {path.suffix for path in records} != {".graph", ".qmi"}:
                raise AssertionError(records)
            stamp = p.main.stat()
            p.main.write_text(body.replace("+1\n", "+2\n"))
            replay = check(compiler, "checked alias replay")
            fresh = check(compiler, "fresh alias check", "--no-cache")
            if replay != fresh or fresh != warm:
                raise AssertionError((compiler, warm, fresh, replay, failures))
            if checked_records(checks) != records:
                raise AssertionError(("checked records changed after replay", checks))
            p.main.write_bytes(source[0])
            os.utime(p.main, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

        p.manifest.write_text(LEFT + f'[dev-deps]\nright = "{VERSION}"\n')
        fresh = check(compiler, "dev-only alias with cache disabled", "--no-cache", hidden=True)
        replay = check(compiler, "dev-only alias with cache enabled", hidden=True)
        if fresh is not None and replay is not None and fresh != replay:
            raise AssertionError((compiler, fresh, replay))
        if has_checked_cache:
            # Bypass the whole-check marker and try the previously checked graph.
            for marker in checks.rglob("*.ok"):
                marker.unlink()
            replay = check(compiler, "dev-only alias without marker", hidden=True)
            if replay != fresh:
                raise AssertionError((compiler, fresh, replay, failures))
            if checked_records(checks) != records:
                raise AssertionError(("checked records changed after replay", checks))
        check_snapshot(p.lock, pinned)
        check_snapshot(p.main, source)

    if failures:
        raise AssertionError("\n".join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--case", choices=("all", "aliases", "cache_toggle"), default="all")
    args = parser.parse_args()
    for case in (aliases, cache_toggle):
        if args.case not in ("all", case.__name__):
            continue
        with tempfile.TemporaryDirectory(prefix="qq-pkg-cache-aliases-") as directory:
            case(args.qq.resolve(), args.qqc.resolve(), Project(Path(directory).resolve()))
        print(case.__name__, "PASS")


if __name__ == "__main__":
    main()
