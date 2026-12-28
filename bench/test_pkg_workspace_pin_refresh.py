#!/usr/bin/env python3
"""Check imports before and after a shared workspace lock refresh."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib

from pkg_test_cases import require_cases
from pkg_workspace_cases import expect, no_locks, output
from seed_fixture import seed_copy
from test_pkg_mvs import package


ROOT = Path(__file__).resolve().parents[1]
INITIAL = "^1.0.0"
TIGHTER = ">=1.1.0 <2.0.0"


def check(qq, qqc, root):
    workspace = root / "workspace"
    app = workspace / "app"
    suite = workspace / "suite"
    for project in app, suite:
        (project / "src").mkdir(parents=True)
    (workspace / "qq.toml").write_text('[workspace]\nmembers=["app","suite"]\n')
    manifest = app / "qq.toml"
    lock = workspace / "qq.lock"
    (suite / "qq.toml").write_text(f'name="suite"\n[dev-deps]\nbridge="{INITIAL}"\n')

    registry = root / "registry"
    (registry / "index").mkdir(parents=True)
    for name, version, value, deps in (
        ("anchor", "1.0.0", 4, ["leaf@1.0.0"]),
        ("bridge", "1.0.0", 10, ["leaf@1.0.0"]),
        ("bridge", "1.1.0", 11, []),
        ("leaf", "1.0.0", 12, []),
        ("spare", "1.0.0", 13, []),
    ):
        package(registry, name, version, deps)
        (registry / "pkgs" / f"{name}-{version}" / "lib.qq").write_text(f"value() int: {value}\n")
    config = dict(HOME=str(root), TMPDIR=str(root), QQ_HOME=str(root / "home"),
                  QQ_CACHE=str(root / "cache"), QQ_CACHE_DIR=str(root / "checks"),
                  QQ_STD=str(ROOT / "std"), QQ_REGISTRY=registry.as_uri())

    def run(tool, cwd, *args):
        return subprocess.run([tool, *args], cwd=cwd, env=config, capture_output=True,
                              text=True, timeout=30)

    def app_deps(*, bridge=INITIAL, anchor=False, spare=False, dev=None):
        text = f'name="app"\n[deps]\nbridge="{bridge}"\n'
        if anchor:
            text += f'anchor="{INITIAL}"\n'
        if spare:
            text += f'spare="{INITIAL}"\n'
        if dev:
            text += f'[dev-deps]\nbridge="{dev}"\n'
        manifest.write_text(text)

    def sync(*args, failure=None):
        result = run(qq, app, "sync", "--json", *args)
        report = json.loads(result.stdout)
        if result.returncode != int(failure is not None) or result.stderr:
            raise AssertionError(result)
        expect(report["ok"], failure is None)
        if failure:
            expect(report["err"], failure)
        return report

    def load(project, name, value=0, *, test=False, failure=None, explicit=True):
        source = "src/main.qq"
        prefix = f"import {name}\n" if explicit else ""
        body = f'test "package route": assert({name}.value()=={value})\n' if test else (
            f"main() int: {name}.value()\n")
        (project / source).write_text(prefix + body)
        args = ("test", "--json", "-t", "interp", source) if test else ("run", "-t", "interp")
        for tool in qq, qqc:
            result = run(tool, project, *args)
            if failure:
                if result.returncode != 1 or failure not in result.stderr + result.stdout:
                    raise AssertionError(result)
            elif test:
                require_cases(result, [source], "package route")
            else:
                if result.returncode != value or result.stdout or result.stderr:
                    raise AssertionError(result)

    app_deps(anchor=True, spare=True)
    expect(sync()["n"], 4)
    old_lock = lock.read_bytes()
    app_deps(bridge=TIGHTER)
    sync("--locked", failure="lock_mvs_conflict:bridge")
    load(app, "bridge", failure="drift:bridge")
    for explicit in True, False:
        load(app, "leaf", failure="E108", explicit=explicit)
    load(app, "spare", 13)
    load(suite, "leaf", failure="E108")
    load(suite, "leaf", 12, test=True)

    # A current route continues to supply a pin also reached by a stale root.
    app_deps(bridge=TIGHTER, anchor=True)
    load(app, "leaf", 12)
    app_deps(dev=TIGHTER)
    load(app, "leaf", 12)
    load(app, "leaf", test=True, failure="E108")
    expect(lock.read_bytes(), old_lock)
    no_locks(app)

    app_deps(bridge=TIGHTER)
    expect(sync()["n"], 1)
    expect(sync("--locked")["fetched"], 0)
    load(app, "bridge", 11)
    load(app, "leaf", failure="E108")


def check_local_changes(qq, qqc, root):
    workspace, registry = root / "workspace", root / "registry"
    app = workspace / "apps/app"
    bridge, units = workspace / "libs/bridge", workspace / "libs/units"
    for project in app, bridge, units:
        (project / "src").mkdir(parents=True)
        (project / "qq.toml").write_text(f'name="{project.name}"\nversion="1.0.0"\n')
    (workspace / "qq.toml").write_text('[workspace]\nmembers=["apps/app","libs/bridge","libs/units"]\n')
    (app / "qq.toml").write_text('name="app"\n[deps]\nbridge={path="../../libs/bridge"}\nextra="1.0.0"\n')
    (app / "src/main.qq").write_text('import bridge\nimport extra\nmain() i32: bridge.value()+extra.value()\n')
    manifest, lib = bridge / "qq.toml", bridge / "src/lib.qq"
    original_manifest, original_lib = manifest.read_text(), 'value() i32: 41\n'
    lib.write_text(original_lib)
    (units / "src/lib.qq").write_text('value() i32: 72\n')
    (registry / "index").mkdir(parents=True)
    package(registry, "extra", "v1.0.0", [])
    (registry / "pkgs/extra-v1.0.0/lib.qq").write_text('value() i32: 1\n')
    cache, lock = root / "cache", workspace / "qq.lock"
    config = dict(HOME=str(root), TMPDIR=str(root), QQ_HOME=str(root / "home"),
                  QQ_CACHE=str(cache), QQ_CACHE_DIR=str(root / "checks"),
                  QQ_STD=str(ROOT / "std"), QQ_REGISTRY=registry.as_uri())

    def run(tool, cwd, *args, code=0):
        return output(tool, cwd, config, *args, code=code)

    def sync(cwd, *args, failure=""):
        report = json.loads(run(qq, cwd, "sync", "--json", *args, code=int(bool(failure))))
        expect(report["ok"], not failure)
        expect(report.get("err", ""), failure)
        return report

    def load(value):
        for tool in qq, qqc:
            expect(run(tool, app, "run", "-t", "interp", code=value), "")

    def pins():
        return {row["name"]: row for row in tomllib.loads(lock.read_text())["pkg"]}

    expect(sync(app)["n"], 2)
    expect(json.loads(run(qq, workspace, "vendor", "--json"))["n"], 2)
    original_lock, extra = lock.read_bytes(), pins()["extra"]
    expect(extra["version"], "v1.0.0")
    registry.rename(root / "offline-registry")
    cache.rename(root / "offline-cache")
    expect(sync(workspace, "--locked")["cached"], 2)
    load(42)

    manifest.write_text(original_manifest + '[deps]\nunits={path="../units"}\n')
    lib.write_text('import units\nvalue() i32: units.value()\n')
    sync(bridge / "src", "--locked", failure="drift:bridge")
    expect(lock.read_bytes(), original_lock)
    expect(sync(bridge / "src"), {"ok": True, "n": 3, "cached": 1, "fetched": 2})
    current = pins()
    expect(current["bridge"]["deps"], ["units"])
    expect(current["extra"], extra)
    load(73)

    # An unchanged local snapshot still has to match the recorded edge list.
    refreshed = lock.read_text()
    inconsistent = refreshed.replace('deps = ["units"]', 'deps = []', 1)
    if inconsistent == refreshed:
        raise AssertionError("missing units edge in refreshed lock")
    lock.write_text(inconsistent)
    sync(workspace, failure="lock_deps_mismatch:bridge")
    expect(lock.read_text(), inconsistent)
    lock.write_text(refreshed)
    (workspace / "vendor/bridge").rename(root / "old-bridge")
    expect(sync(workspace, "--locked")["cached"], 3)

    manifest.write_text(original_manifest)
    lib.write_text(original_lib)
    expect(sync(workspace), {"ok": True, "n": 2, "cached": 1, "fetched": 1})
    expect(lock.read_bytes(), original_lock)
    no_locks(app, bridge)
    load(42)

    # Repeating an exact requirement keeps its vendor pin while adding a new dependency.
    member = app / "qq.toml"
    before = member.read_bytes()
    nested = app / "src"
    args = ("add", "extra@1.0.0", "../../../libs/units", "--json")
    reg_url = config.pop("QQ_REGISTRY")
    planned = json.loads(run(qq, nested, *args, "--dry-run"))
    if not planned["dry"] or [p["name"] for p in planned["pkgs"]] != ["extra", "units"]:
        raise AssertionError(planned)
    expect(planned["pkgs"][0]["sha256"], extra["sha256"])
    expect((member.read_bytes(), lock.read_bytes()), (before, original_lock))
    changed = json.loads(run(qq, nested, "add", "extra@1.0.1", "--json", code=1))
    expect(changed, {"ok": False, "err": "no_registry"})
    expect((member.read_bytes(), lock.read_bytes()), (before, original_lock))
    ranged = before.replace(b'extra="1.0.0"', b'extra="^1.0.0"')
    if ranged == before:
        raise AssertionError("missing exact requirement")
    member.write_bytes(ranged)
    refreshed = json.loads(run(qq, nested, "add", "extra@^1.0.0", "--json", code=1))
    expect(refreshed, {"ok": False, "err": "no_registry"})
    expect((member.read_bytes(), lock.read_bytes()), (ranged, original_lock))
    member.write_bytes(before)
    config["QQ_REGISTRY"] = reg_url + "/"
    result = json.loads(run(qq, nested, *args))
    if not result["ok"]:
        raise AssertionError(result)
    current = pins()
    expect(current["extra"], extra)
    if "units" not in current:
        raise AssertionError(current)
    deps = tomllib.loads(member.read_text())["deps"]
    expect(deps["extra"], "1.0.0")
    expect(deps["units"], {"path": "../../libs/units"})
    no_locks(app)
    load(42)

    # An explicitly different registry still resolves the repeated version afresh.
    alternate = root / "alternate"
    (alternate / "index").mkdir(parents=True)
    package(alternate, "extra")
    (alternate / "pkgs/extra-1.0.0/lib.qq").write_text("value() int: 9\n")
    config["QQ_REGISTRY"] = alternate.as_uri()
    before, old_lock = member.read_bytes(), lock.read_bytes()
    planned = json.loads(run(qq, nested, "add", "extra@1.0.0", "--dry-run", "--json"))
    if not planned["dry"] or planned["pkgs"][0]["sha256"] == extra["sha256"]:
        raise AssertionError(planned)
    expect((member.read_bytes(), lock.read_bytes()), (before, old_lock))


def check_registry_aliases(qq, qqc, root):
    # A literal percent spelling must still match after the registry goes offline.
    registry = root / "registry%20literal"
    (registry / "index").mkdir(parents=True)
    package(registry, "unit")
    plain = f"file://{registry.as_posix()}"
    localhost = f"file://localhost{registry.as_posix()}"
    routes = ((root / "plain", plain, localhost), (root / "localhost", localhost, plain))
    forward = seed_copy(root / "forward", qqc, forward_to=qq)
    config = dict(HOME=str(root), TMPDIR=str(root), QQ_HOME=str(root / "home"),
                  QQ_CACHE_DIR=str(root / "checks"), QQ_STD=str(ROOT / "std"))

    def run(tool, cwd, origin, cache, *args, code=0):
        settings = dict(config, QQ_REGISTRY=origin, QQ_CACHE=str(cache))
        return json.loads(output(tool, cwd, settings, *args, "--json", code=code))

    def snapshot(workspace):
        lock = workspace / "qq.lock"
        return lock.read_bytes(), lock.stat().st_mtime_ns

    stamps = []
    for workspace, origin, _ in routes:
        app, cache = workspace / "app", workspace / "cache"
        app.mkdir(parents=True)
        (workspace / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
        (app / "qq.toml").write_text('name = "app"\n[deps]\nunit = "1.0.0"\n')
        expect(run(qq, app, origin, cache, "sync"), dict(ok=True, n=1, cached=0, fetched=1))
        expect(run(qq, workspace, origin, cache, "vendor"), dict(ok=True, n=1))
        cache.rename(workspace / "previous-cache")
        before = snapshot(workspace)
        expect(tomllib.loads(before[0].decode())["pkg"][0]["source"], f"registry:{origin}#unit@1.0.0")
        stamps.append(before)

    offline = registry.rename(root / "offline")
    for (workspace, _, alias), before in zip(routes, stamps, strict=True):
        app, cache = workspace / "app", workspace / "cold-cache"
        for tool, cwd in ((qq, workspace), (forward, app)):
            expect(run(tool, cwd, alias, cache, "sync", "--locked"), dict(ok=True, n=1, cached=1, fetched=0))
            expect(run(tool, cwd, alias, cache, "pkg-verify"), dict(ok=True, n=1))
            expect(run(tool, cwd, alias, cache, "vendor"), dict(ok=True, n=1))
        other = (root / "different-registry").as_uri()
        expect(run(qq, app, other, cache, "sync", "--locked", code=1), dict(ok=False, err="drift:unit"))
        expect(snapshot(workspace), before)
        if cache.exists():
            raise AssertionError(("unexpected package cache", cache))

    # Restore from the pinned origin when only the equivalent URI is configured.
    offline.rename(registry)
    workspace, _, alias = routes[0]
    (workspace / "vendor").rename(workspace / "previous-vendor")
    expect(run(qq, workspace, alias, workspace / "cold-cache", "sync"), dict(ok=True, n=1, cached=0, fetched=1))
    expect(snapshot(workspace)[0], stamps[0][0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-workspace-pin-") as tmp:
        root = Path(tmp).resolve()
        check(args.qq.resolve(), args.qqc.resolve(), root / "registry-pins")
        check_local_changes(args.qq.resolve(), args.qqc.resolve(), root / "local-pins")
        if os.name == "posix":
            check_registry_aliases(args.qq.resolve(), args.qqc.resolve(), root / "registry-aliases")
    print("PASS workspace pins, transitive imports, offline local edits and registry origins")


if __name__ == "__main__":
    main()
