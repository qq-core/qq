#!/usr/bin/env python3
"""Check live path imports with no shared package cache after initial sync."""

import argparse
import json
import os
import platform
from pathlib import Path
import subprocess
import sys
import tempfile

from pkg_live_cache import check_cache
from pkg_live_retry import MISSING_ALPHA, check_deferred_routes, diagnostic_offset

ROOT = Path(__file__).resolve().parents[1]


def _runner(base, app, cache):
    config = dict(os.environ, QQ_CACHE=str(cache), QQ_HOME=str(base / "home"),
                  QQ_CACHE_DIR=str(base / "checks"), QQ_STD=str(ROOT / "std"))
    config.pop("QQ_NO_CACHE", None)

    def run(*args, code=0):
        result = subprocess.run(args, cwd=app, env=config, text=True, capture_output=True, timeout=30)
        if result.returncode != code or result.stderr:
            raise AssertionError(("expected exit", code, result))
        return result.stdout

    return run


def check(qq, qqc, root):
    app, units, scale = (root / name for name in ("app", "units", "scale"))
    for package in (app, units, scale):
        package.mkdir()
    (app / "qq.toml").write_text('name="app"\n[deps]\nunits={path="../units"}\n')
    metadata = units / "qq.toml"
    edge = '[deps]\nscale={path="../scale"}\n'
    metadata.write_text('name="units"\ninfo={rows=[\n [1],\n [2]\n]}\n' + edge)
    # A nested array row is data. The path after it selects the live source tree.
    (scale / "qq.toml").write_text('name="scale"\nlabels=[\n ["one"], # first\n ["two"]\n]\nsrc_dir="code"\n')
    (scale / "code").mkdir()
    (scale / "lib.qq").write_text("factor() int: 17\n")
    (app / "main.qq").write_text("import units\nmain() int: units.value()\n")
    direct, nested = units / "lib.qq", scale / "code/lib.qq"
    direct.write_text("import scale\nvalue() int: scale.factor()\n")
    nested.write_text("factor() int: 7\n")
    cache = root / "packages"
    run = _runner(root, app, cache)
    result = json.loads(run(qq, "sync", "--json"))
    if result.get("n") != 2:
        raise AssertionError(result)
    cache.rename(root / "offline")
    lock = (app / "qq.lock").read_bytes()

    def unchanged():
        if cache.exists() or (app / "qq.lock").read_bytes() != lock:
            raise AssertionError("live import changed the cache or lockfile")

    for code in (7, 8, 9):
        if code == 8:
            direct.write_text("import scale\nvalue() int: scale.factor()+1\n")
        if code == 9:
            nested.write_text("factor() int: 8\n")
        for tool in qq, qqc:
            run(tool, "run", "-t", "interp", "main.qq", code=code)
        unchanged()

    # Only dependency specs must fit on one line. A literal backslash is valid text.
    metadata.write_text(r'description="\\u0000"' + "\n" + edge)
    for tool in qq, qqc:
        run(tool, "run", "-t", "interp", "main.qq", code=9)
    for body, error in (
        ('[package]\ndescription="\\u0000"\n' + edge, "bad_escape"),
        ('[deps]\nscale={path="../scale", label="""\nexample"""}\n', "bad_spec:scale"),
    ):
        metadata.write_text(body)
        for tool in qq, qqc:
            report = json.loads(run(tool, "check", "--json", "main.qq", code=1))
            if report["ok"] or error not in report["errors"][0]["msg"]:
                raise AssertionError(report)
        unchanged()

    # Both manifests and imports agree with the lock, but its packages now form a cycle.
    metadata.write_text(edge)
    direct.write_text("import scale\nvalue() int: scale.factor()\nbase() int: 9\n")
    (scale / "qq.toml").write_text('[deps]\nunits={path="../units"}\n')
    (scale / "lib.qq").write_text("import units\nfactor() int: units.base()\n")
    lock = lock.replace(b"deps = []", b'deps = ["units"]')
    (app / "qq.lock").write_bytes(lock)
    for tool in qq, qqc:
        report = json.loads(run(tool, "check", "--json", "main.qq", code=1))
        if report["ok"] or "cycle" not in report["errors"][0]["msg"]:
            raise AssertionError(report)
    unchanged()


def parent_alias(qq, qqc, root):
    app, checkout = root / "app", root / "checkout"
    units, scale = checkout / "units", checkout / "scale"
    for path in app, units, scale, checkout / "step":
        path.mkdir(parents=True)
    (root / "alias").symlink_to(checkout / "step", target_is_directory=True)
    (root / "shared").symlink_to(checkout, target_is_directory=True)
    (app / "qq.toml").write_text('[deps]\nunits={path="../alias/../units"}\n')
    (app / "main.qq").write_text("import units\nmain() int: units.value()\n")
    (units / "qq.toml").write_text('[deps]\nscale={path="../../shared/scale"}\n')
    (units / "lib.qq").write_text("import scale\nvalue() int: scale.factor()\n")
    (scale / "qq.toml").write_text('name="scale"\n')
    factor = scale / "lib.qq"
    factor.write_text("factor() int: 7\n")
    cache = root / "cache"
    run = _runner(root, app, cache)
    run(qq, "sync")
    lock = (app / "qq.lock").read_bytes()
    if b'path:../alias/../units"' not in lock or b'path:../checkout/scale"' not in lock:
        raise AssertionError(lock)
    run(qq, "sync", "--locked")
    run(qq, "pkg-verify")
    run(qq, "vendor")
    cache.rename(root / "offline")
    run(qq, "sync", "--locked")
    for value in 7, 8:
        factor.write_text(f"factor() int: {value}\n")
        for tool in qq, qqc:
            run(tool, "run", "-t", "interp", "main.qq", code=value)
    if cache.exists() or (app / "qq.lock").read_bytes() != lock:
        raise AssertionError("live alias changed the cache or lock")
    units.rename(checkout / "moved")
    units.symlink_to(checkout / "moved", target_is_directory=True)
    for flags in (), ("--locked",):
        issue = json.loads(run(qq, "sync", *flags, "--json", code=1))
        if not issue["err"].startswith("symlink:"):
            raise AssertionError(issue)


def cached_edits(qq, qqc, base):
    # Size and timestamps alone cannot tell the compiler which code it is building.
    ws = base / "suite"
    app, units = ws / "app", ws / "units"
    for package in app, units:
        (package / "src").mkdir(parents=True)
        (package / "qq.toml").write_text(f'name="{package.name}"\n')
    (ws / "qq.toml").write_text('[workspace]\nmembers=["app","units"]\n')
    (app / "src/main.qq").write_text("import units\nmain() int: units.value()\n")
    source = units / "src/lib.qq"
    source.write_text("value() int: 17\n")
    stamp = source.stat()
    cache = base / "packages"
    run = _runner(base, app, cache)
    run(qq, "add", "../units", "--json")
    pin = ws / "qq.lock"
    saved = pin.read_bytes()
    manifest = (app / "qq.toml").read_bytes()

    def snapshots():
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in cache.rglob("lib.qq")}

    initial = snapshots()
    if len(initial) != 1 or next(iter(initial.values()))[1] != source.read_bytes():
        raise AssertionError(("initial path snapshot", initial))
    binary = base / "program"
    for value in (17, 29, 43):
        if value == 43:
            cache.rename(base / "offline")
        if value != 17:
            source.write_text(f"value() int: {value}\n")
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            now = source.stat()
            if (now.st_size, now.st_mtime_ns) != (stamp.st_size, stamp.st_mtime_ns):
                raise AssertionError((stamp, now))
        for compiler in qq, qqc:
            run(compiler, "run", "-t", "interp", "src/main.qq", code=value)
        if sys.platform == "linux" and platform.machine() == "x86_64":
            run(qq, "build", "--release", "-t", "x86_64-linux", "-o", binary, "src/main.qq")
            run(binary, code=value)
        if value != 43 and snapshots() != initial:
            raise AssertionError("live build changed the package snapshot")
        if value == 29:
            for command in (("sync", "--locked"), ("pkg-verify",)):
                result = json.loads(run(qq, *command, "--json", code=1))
                if result.get("err") != "drift:units":
                    raise AssertionError((command, result))
        if (app / "qq.toml").read_bytes() != manifest:
            raise AssertionError("live build changed the manifest")
        if pin.read_bytes() != saved or list(ws.rglob("qq.lock")) != [pin]:
            raise AssertionError("live build changed the shared lock")
    if cache.exists():
        raise AssertionError("live build recreated the package cache")


def member_edits(qq, qqc, base):
    # Changing units also changes the bytes of its containing bridge tree.
    ws = base / "suite"
    app, bridge = ws / "app", ws / "bridge"
    units = bridge / "modules/units"
    for project in app, bridge, units, ws / "blue", ws / "green":
        (project / "src").mkdir(parents=True)
    (ws / "qq.toml").write_text('[workspace]\nmembers=["app","bridge","bridge/modules/units"]\n')
    (app / "qq.toml").write_text('name="app"\n[deps]\nbridge={path="../bridge"}\n')
    (app / "src/main.qq").write_text("import bridge\nmain() int: bridge.value()\n")
    (bridge / "qq.toml").write_text('name="bridge"\n[deps]\nunits={path="modules/units"}\n')
    (bridge / "src/lib.qq").write_text("import units\nvalue() int: units.value()\n")
    manifest, lock = units / "qq.toml", ws / "qq.lock"
    manifest.write_text('name="units"\n')
    (units / "src/lib.qq").write_text("value() int: 7\n")
    for name, number in (("blue", 11), ("green", 12)):
        (ws / name / "qq.toml").write_text(f'name="{name}"\n')
        (ws / name / "src/lib.qq").write_text(f"value() int: {number}\n")
    config = dict(os.environ, QQ_CACHE=str(base / "cache"), QQ_CACHE_DIR=str(base / "checks"),
                  QQ_STD=str(ROOT / "std"))

    def run(*args, cwd=units, error=""):
        p = subprocess.run([qq, *args, "--json"], cwd=cwd, env=config,
                           text=True, capture_output=True, timeout=30)
        if p.returncode != int(bool(error)) or p.stderr:
            raise AssertionError(p)
        row = json.loads(p.stdout)
        if row.get("err", "") != error:
            raise AssertionError(row)
        return row

    def snapshot():
        return manifest.read_bytes(), lock.read_bytes()

    def unchanged(before):
        if snapshot() != before:
            raise AssertionError("unexpected change to the manifest or shared lock")

    def expect_count(count, *command):
        report = run(*command)
        if report["n"] != count:
            raise AssertionError((command, count, report))

    def verified(count):
        before = snapshot()
        for command in [("sync", "--locked"), ("pkg-verify",), ("sync",)]:
            expect_count(count, *command)
        for compiler in qq, qqc:
            p = subprocess.run([compiler, "run", "-t", "interp"], cwd=app, env=config,
                               text=True, capture_output=True, timeout=30)
            if p.returncode != 7 or p.stderr:
                raise AssertionError(p)
        unchanged(before)

    def add(name, *command):
        before = snapshot()
        args = [*command, os.path.relpath(ws / name, units / "src"), "--as", "codec"]
        dry = run(*args, "--dry-run", cwd=units / "src")
        unchanged(before)
        actual = run(*args, cwd=units / "src")
        if not dry["dry"] or actual["pkgs"] != dry["pkgs"]:
            raise AssertionError((args, dry, actual))
        if f"path:{name}" not in lock.read_text():
            raise AssertionError((name, lock.read_text()))

    def route(project, *path):
        report = run("why", "codec", cwd=project)
        if report["path"] != list(path):
            raise AssertionError((project, path, report))

    expect_count(2, "sync")
    original = snapshot()
    for target in (units, app):
        for flags in (["--dry-run"], []):
            run("add", os.path.relpath(target, units), *flags, error="cycle")
            unchanged(original)
    for name in ("blue", "green"):
        add(name, "add")
        route(app, "bridge", "units", "codec")
        verified(3)
    run("rm", "codec")
    verified(2)
    unchanged(original)

    # Only units can use its test dependency, even though app reaches units.
    for cmd, name in (("add", "blue"), ("get", "green")):
        add(name, cmd, "--dev")
        route(units, "codec")
        run("why", "codec", cwd=app, error="unreachable:codec")
        verified(3)

    before = snapshot()
    run("rm", "codec", error="not_found:codec")
    run("add", "--dev", "codec=../../../green", "codec=../../../blue", error="dup_dep:codec")
    unchanged(before)
    run("add", "codec=../../../green")
    shared = snapshot()
    run("get", "--dev", "codec=../../../blue", error="drift:codec")
    unchanged(shared)
    run("rm", "codec", "--dev")
    if "[dev-deps]" in manifest.read_text():
        raise AssertionError(manifest.read_text())
    route(app, "bridge", "units", "codec")
    verified(3)
    run("rm", "codec")
    unchanged(original)


def shared_import_order(qq, qqc, base, depth):
    workspace = base / "workspace"
    app = workspace / "app"
    leaf = base / "leaf"
    parents = ("alpha", "zeta") if depth == 1 else ("alpha", "eta", "zeta")
    (app / "src").mkdir(parents=True)
    (leaf / "src").mkdir(parents=True)
    (workspace / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    (app / "qq.toml").write_text(
        'name = "app"\n[deps]\nalpha = { path = "../../alpha" }\n[dev-deps]\n' +
        "".join(f'{name} = {{ path = "../../{name}" }}\n' for name in parents[1:])
    )

    def package(name, dependency=""):
        folder = base / name
        (folder / "src").mkdir(parents=True)
        text = f'name = "{name}"\n'
        if dependency:
            text += f'[deps]\n{dependency} = {{ path = "../{dependency}" }}\n'
        (folder / "qq.toml").write_text(text)
        (folder / "src/lib.qq").write_text("value() int: 5\n")

    for name in parents:
        intermediate = "leaf"
        if depth == 2:
            intermediate = f"{name}_middle"
            package(intermediate, "leaf")
        package(name, intermediate)
    zeta = base / "zeta"
    manifest = (zeta / "qq.toml").read_text()
    (leaf / "qq.toml").write_text('name = "leaf"\n')
    (leaf / "src/lib.qq").write_text("value() int: 7\n")
    (app / "src/zeta.qq").write_text("value() int: 100\n")
    target = app / "src/order_test.qq"
    config = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(base / "home"),
                  QQ_CACHE=str(base / "cache"), QQ_NO_CACHE="1")

    def run(tool, *args):
        return subprocess.run([tool, *args], cwd=app, env=config,
                              capture_output=True, text=True, timeout=30)

    synced = run(qq, "sync", "--json")
    if synced.returncode or json.loads(synced.stdout)["n"] != depth * len(parents) + 1:
        raise AssertionError(synced)
    lock = workspace / "qq.lock"
    saved = lock.read_bytes()

    def check_imports(imports, expr, error=""):
        target.write_text("".join(f"import {name}\n" for name in imports) +
                          f'test "shared leaf": assert({expr})\n')
        for tool in qq, qqc:
            result = run(tool, "test", "-t", "interp", "--json", "src/order_test.qq")
            if result.returncode != int(bool(error)):
                raise AssertionError((depth, imports, result))
            if error:
                if diagnostic_offset(result.stderr, error) < 0:
                    raise AssertionError((depth, imports, result))
            else:
                if json.loads(result.stdout)["passed"] != 1:
                    raise AssertionError((depth, imports, result))
        if lock.read_bytes() != saved or (app / "qq.lock").exists():
            raise AssertionError((imports, "test changed the workspace locks"))

    orders = (("zeta", "leaf"), ("leaf", "zeta"))
    for imports in orders:
        check_imports(imports, "leaf.value() + zeta.value() == 12")
    (base / "alpha").rename(base / "offline")
    for imports in orders:
        check_imports(imports, "leaf.value() + zeta.value() == 12")
    check_imports(("zeta",), "leaf.value() + zeta.value() == 12")
    check_imports((), "leaf.value() == 7", MISSING_ALPHA)
    check_imports(("leaf",), "leaf.value() == 7", MISSING_ALPHA)
    for imports in (('"./zeta"', "leaf"), ("leaf", '"./zeta"')):
        check_imports(imports, "leaf.value() + zeta.value() == 107", MISSING_ALPHA)
    release = app / "src/main.qq"
    release.write_text("import leaf\nimport zeta\nmain() int: leaf.value() + zeta.value()\n")
    for tool in qq, qqc:
        result = run(tool, "run", "-t", "interp", "src/main.qq")
        if result.returncode != 1 or diagnostic_offset(result.stderr, MISSING_ALPHA) < 0:
            raise AssertionError(result)
    (app / "src/zeta").mkdir()
    (app / "src/zeta/sub.qq").write_text("value() int: 100\n")
    check_imports(("leaf", '"zeta/sub" as sub'), "leaf.value() + sub.value() == 107", MISSING_ALPHA)
    (zeta / "src/sub.qq").write_text("value() int: 5\n")
    for imports in (("leaf", '"zeta/sub" as sub'), ('"zeta/sub" as sub', "leaf")):
        check_imports(imports, "leaf.value() + sub.value() == 12")
    (zeta / "qq.toml").write_text('src = "occupied"\n' + manifest)
    (zeta / "occupied").write_text("file, not a directory\n")
    check_imports(("leaf", "zeta"), "leaf.value() == 7", MISSING_ALPHA)
    check_imports(("zeta", "leaf"), "leaf.value() == 7", "not_dir:")
    (zeta / "qq.toml").write_text(manifest)
    if depth == 2:
        (base / "eta_middle/qq.toml").write_text('name = "eta_middle"\n')
        for imports in (("leaf", "eta", "zeta"), ("leaf", "zeta", "eta")):
            check_imports(imports, "leaf.value() + eta.value() + zeta.value() == 17")
        check_imports(("leaf", "eta"), "leaf.value() == 7", MISSING_ALPHA)
        if os.name != "nt":
            middle = base / "zeta_middle"
            (middle / "src").rename(middle / "saved")
            (middle / "src").symlink_to(middle / "absent", target_is_directory=True)
            check_imports(("leaf", "zeta"), "leaf.value() == 7", MISSING_ALPHA)
    print(f"PASS shared live imports at path depth {depth}")


def shared_import_policy(qq, qqc, base):
    workspace = base / "workspace"
    app = workspace / "app"
    alpha, zeta, leaf = (base / name for name in ("alpha", "zeta", "leaf"))
    for project in (app, alpha, zeta, leaf):
        (project / "src").mkdir(parents=True)
    (workspace / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    manifest = app / "qq.toml"
    deps = ('name = "app"\n[deps]\nalpha = { path = "../../alpha" }\n'
            'zeta = { path = "../../zeta" }\n')
    owner_grant = '[allow-unsafe]\nzeta = ["mem"]\n'
    leaf_grant = '[allow-unsafe]\nleaf = ["mem"]\n'
    manifest.write_text(deps + owner_grant)
    for parent in (alpha, zeta):
        (parent / "qq.toml").write_text(f'name = "{parent.name}"\n[deps]\nleaf = {{ path = "../leaf" }}\n')
        (parent / "src/lib.qq").write_text("value() int: 5\n")
    (leaf / "qq.toml").write_text('name = "leaf"\n')
    (leaf / "src/lib.qq").write_text("pub import std/mem: cmp\nvalue() int: 7\n")
    (zeta / "src/leaf.qq").write_text("cmp(a,b *byte,n uint) int: 0\n")
    dormant = zeta / "src/unused.qq"
    pinned = "import leaf: cmp\n_read(a,b *byte) int: cmp(a,b,1)\n"
    dormant.write_text(pinned)
    target = app / "src/main.qq"
    target.write_text("import zeta\nmain() int: zeta.value()\n")
    config = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(base / "home"),
                  QQ_CACHE=str(base / "cache"), QQ_NO_CACHE="1")

    def run(tool, *args):
        return subprocess.run([tool, *args, "--json"], cwd=app, env=config,
                              capture_output=True, text=True, timeout=30)

    synced = run(qq, "sync")
    if synced.returncode or json.loads(synced.stdout)["n"] != 3:
        raise AssertionError(synced)
    lock = workspace / "qq.lock"
    saved = lock.read_bytes()
    alpha.rename(base / "alpha-offline")
    (base / "cache").rename(base / "cache-offline")
    local = pinned.replace("import leaf", 'import "./leaf"')
    for grant, source, denied in ((owner_grant, pinned, False), ("", pinned, True),
                                  (leaf_grant, pinned, True), ("", local, False)):
        manifest.write_text(deps + grant)
        dormant.write_text(source)
        # The dormant check opens the pinned leaf itself in the first layout.
        for imports in (("zeta",), ("zeta", "leaf"), ("leaf", "zeta")):
            target.write_text("".join(f"import {name}\n" for name in imports) +
                              "main() int: zeta.value()\n")
            for tool in qq, qqc:
                result = run(tool, "check", "src/main.qq")
                if result.returncode != int(denied):
                    raise AssertionError((imports, result))
                report = json.loads(result.stdout)
                if denied:
                    diag = report["errors"][0]
                    if diag["code"] != "E105":
                        raise AssertionError((imports, result))
                    if not all(s in diag["msg"] for s in ("zeta", "'mem'", "_read")):
                        raise AssertionError(result)
                else:
                    if not report["ok"]:
                        raise AssertionError((imports, result))
            if lock.read_bytes() != saved or (base / "cache").exists():
                raise AssertionError((imports, "check changed the lock or cache"))
    print("PASS package policy follows the loaded live routes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    qq, seed = args.qq.resolve(), args.qqc.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-live-path-") as folder:
        check(qq, seed, Path(folder).resolve())
    if os.name != "nt":
        with tempfile.TemporaryDirectory(prefix="qq-live-alias-") as folder:
            parent_alias(qq, seed, Path(folder).resolve())
    with tempfile.TemporaryDirectory(prefix="qq-cached-edits-") as folder:
        cached_edits(qq, seed, Path(folder).resolve())
    with tempfile.TemporaryDirectory(prefix="qq-member-edits-") as folder:
        member_edits(qq, seed, Path(folder).resolve())
    for depth in (1, 2):
        with tempfile.TemporaryDirectory(prefix="qq-shared-live-import-order-") as folder:
            shared_import_order(qq, seed, Path(folder).resolve(), depth)
    with tempfile.TemporaryDirectory(prefix="qq-live-route-retry-") as folder:
        check_deferred_routes(qq, seed, Path(folder).resolve(), ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-live-policy-route-") as folder:
        shared_import_policy(qq, seed, Path(folder).resolve())
    check_cache(qq, seed)
    print("PASS both compilers see live sources and coherent workspace member edits")
