#!/usr/bin/env python3
"""Check cross-target builds keep live workspace dependencies and one stable lock."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier

from direct_host import direct_runner
from pkg_mvs_fixture import ROOT, Project, V
from pkg_vendor_cases import command
from test_pkg_vendor import workspace

TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux")


def run(compiler, args, cwd, env, code=0, error=""):
    result = subprocess.run([compiler, *args], cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    if result.returncode != code or (error not in result.stderr if error else result.stderr):
        raise AssertionError(result)
    return result


def execute(out, cwd, env, expected, runner=()):
    result = subprocess.run([*runner, out], cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
    if (result.returncode, result.stdout, result.stderr) != (expected, "", ""):
        raise AssertionError((expected, result))


def check_lock(root, expected, *members):
    if (root / "qq.lock").read_bytes() != expected:
        raise AssertionError(("shared lock changed", root))
    for member in members:
        if (member / "qq.lock").exists():
            raise AssertionError(("unexpected member lock", member))


def check_drift(compiler, app, env, root, expected, *members):
    rejected = run(compiler, ["sync", "--locked", "--json"], app, env, code=1)
    if rejected.stdout.strip() != '{"ok":false,"err":"drift:units"}':
        raise AssertionError(rejected)
    check_lock(root, expected, app, *members)


def check(compiler: Path, root: Path) -> bool:
    app = root / "apps" / "app"
    bridge = root / "libs" / "bridge"
    units = root / "libs" / "units"
    for package in (app, bridge, units):
        (package / "src").mkdir(parents=True)

    (root / "qq.toml").write_text(
        '[workspace]\nmembers = ["apps/app", "libs/bridge", "libs/units"]\n'
    )
    (app / "qq.toml").write_text(
        'name = "app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
        '[deps]\nbridge = { path = "../../libs/bridge" }\n'
    )
    (bridge / "qq.toml").write_text(
        'name = "bridge"\nversion = "1.0.0"\n'
        '[deps]\nunits = { path = "../units" }\n'
    )
    (units / "qq.toml").write_text('name = "units"\nversion = "1.0.0"\n')
    (app / "src" / "main.qq").write_text("import bridge\nmain() int: bridge.value()\n")
    (bridge / "src" / "lib.qq").write_text("import units\nvalue() int: units.value()\n")
    leaf_source = units / "src" / "lib.qq"
    leaf_source.write_text("value() int: 17\n")

    env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
               QQ_CACHE_DIR=str(root / "checks"), QQ_STD=str(ROOT / "std"))
    workspace_lock = root / "qq.lock"

    run(compiler, ["sync", "--json"], app, env)
    lock = workspace_lock.read_bytes()
    if b'name = "bridge"' not in lock or b'name = "units"' not in lock:
        raise AssertionError(lock)
    check_lock(root, lock, app, bridge, units)

    targets = [(target, direct_runner(target, root)) for target in TARGETS]
    targets = [(target, runner) for target, runner in targets if runner is not None]
    if not targets:
        print("SKIP workspace target test requires an executable Linux target runner")
        return False

    def build_targets(value: int, lock: bytes, phase: str, locked: bool = True) -> None:
        if locked:
            run(compiler, ["sync", "--locked", "--json"], app, env)
        for target, runner in targets:
            output = root / f"{phase}-{compiler.name}-{target}-{value}"
            run(compiler, ["build", "-t", target, "--release", "--verify-output",
                           "src/main.qq", "-o", str(output)], app, env)
            execute(output, app, env, value, runner)
            check_lock(root, lock, app, bridge, units)

    build_targets(17, lock, "initial")
    leaf_source.write_text("value() int: 23\n")
    build_targets(23, lock, "live", locked=False)
    check_drift(compiler, app, env, root, lock, bridge, units)
    run(compiler, ["sync", "--json"], app, env)
    refreshed_lock = workspace_lock.read_bytes()
    if refreshed_lock == lock:
        raise AssertionError("local path source edit did not refresh its lock hash")
    build_targets(23, refreshed_lock, "refreshed")
    check_registry_vendor(compiler, root / "registry-replay", *targets[0])
    return True


def check_registry_vendor(compiler: Path, root: Path, target: str, runner: tuple[str, ...]) -> None:
    project = Project(root, compiler, None)
    ws = workspace(project)
    assets = project.registry / "pkgs" / f"common-{V}" / "assets"
    assets.mkdir()
    for i in range(32):
        (assets / f"data-{i:02}.txt").write_bytes(b"package data\n" * 512)
    project.sync(mid=V, common=V, sibling=V)
    before = project.snapshot()
    relocated = root / "relocated-cache"
    project.cache.rename(relocated)
    project.registry.rename(root / "offline-registry")
    project.config["QQ_CACHE"] = str(relocated)
    empty = root / "empty-cache"
    cold = dict(project.config, QQ_CACHE=str(empty), QQ_CACHE_DIR=str(root / "cold-checks"))
    entry = project.app / "src/main.qq"

    def build(phase, cwd, env, missing=False):
        out = root / phase
        args = ["build", "-t", target, "--release", "--verify-output", str(entry.relative_to(cwd)), "-o", str(out)]
        if missing:
            run(compiler, args, cwd, env, code=1, error="cache_missing")
            if out.exists() or empty.exists():
                raise AssertionError(("missing cache created an output or cache", out, empty))
        else:
            run(compiler, args, cwd, env)
            execute(out, cwd, env, 7, runner)
        if before != project.snapshot():
            raise AssertionError((phase, "workspace manifest or lock changed"))

    build("warm", project.app, project.config)
    build("missing", ws, cold, missing=True)
    vendor = ws / "vendor"
    expected = {"ok": True, "n": 3}
    for precreate in (False, True):
        if precreate:
            vendor.mkdir()
        ready = Barrier(2)

        def publish(cwd, ready=ready):
            ready.wait(timeout=10)
            return command(project, "vendor", cwd=cwd)

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(publish, (ws, project.app)))
        if results != [expected, expected]:
            raise AssertionError(("concurrent vendor results", results))
        entries = {entry.name for entry in vendor.iterdir()}
        if entries != {"mid", "common", "sibling"}:
            raise AssertionError(("concurrent vendor contents", entries))
        for cwd in (ws, project.app):
            row = command(project, "pkg-verify", cwd=cwd, cold=True)
            if row != expected:
                raise AssertionError(("offline verification", cwd, row))
        if not precreate:
            vendor.rename(root / "first-vendor")
    build("vendored", ws, cold)
    if empty.exists() or (project.app / "qq.lock").exists():
        raise AssertionError("offline build created a cache or member lock")
    print(f"PASS {target} workspace registry pins build from relocated cache and offline vendor")


def check_bundle_lock(compiler: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-workspace-bundle-lock-") as tmp:
        root = Path(tmp).resolve()
        app, units = root / "apps/app", root / "libs/units"
        (app / "src").mkdir(parents=True)
        (units / "src").mkdir(parents=True)
        (root / "qq.toml").write_text('[workspace]\nmembers = ["apps/app", "libs/units"]\n')
        (app / "qq.toml").write_text(
            'name = "app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
            '[deps]\nunits = { path = "../../libs/units" }\n'
            '[allow-unsafe]\nunits = ["mem", "extern"]\n'
        )
        (units / "qq.toml").write_text(
            'name = "units"\nversion = "1.0.0"\n[link]\nc_sources = ["units.c"]\n'
        )
        source = units / "units.c"
        source.write_text("int units_value(void) { return 17; }\n")
        (units / "src/lib.qq").write_text(
            'extern "units_value" units_value() i32 uses io\n'
            "value() int uses io mem: units_value()\n"
        )
        (app / "src/main.qq").write_text(
            "import units\nmain() int uses io mem: units.value()\n"
        )
        env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                   QQ_STD=str(ROOT / "std"))
        lock_path = root / "qq.lock"

        run(compiler, ["sync", "--json"], app, env)
        lock = lock_path.read_bytes()
        check_lock(root, lock, app, units)

        def built(value, phase, expected):
            output = root / phase
            run(compiler, ["build", "-t", "native", "--release", "src/main.qq", "-o", str(output)], app, env)
            execute(output, app, env, value)
            check_lock(root, expected, app, units)

        built(17, "initial", lock)
        source.write_text("int units_value(void) { return 23; }\n")
        check_drift(compiler, app, env, root, lock, units)
        built(23, "live", lock)
        run(compiler, ["sync", "--json"], app, env)
        refreshed = lock_path.read_bytes()
        if refreshed == lock:
            raise AssertionError("bundled C source edit did not refresh its package hash")
        built(23, "refreshed", refreshed)


def check_path_identity(compiler: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-workspace-path-identity-") as tmp:
        root = Path(tmp).resolve()
        app, bridge, units = root / "apps/app", root / "libs/bridge", root / "libs/units"
        alt = root / "alt/units"
        for package in (app, bridge, units, alt):
            (package / "src").mkdir(parents=True)
        (root / "qq.toml").write_text(
            '[workspace]\nmembers = ["apps/app", "libs/bridge", "libs/units"]\n'
        )
        (app / "qq.toml").write_text(
            'name = "app"\nversion = "0.1.0"\n[deps]\nbridge = { path = "../../libs/bridge" }\n'
        )
        (bridge / "qq.toml").write_text(
            'name = "bridge"\nversion = "1.0.0"\n[deps]\nunits = { path = "../units" }\n'
        )
        units_manifest = 'name = "units"\nversion = "1.0.0"\n'
        units_source = "value() int: 7\n"
        for package in (units, alt):
            (package / "qq.toml").write_text(units_manifest)
            (package / "src/lib.qq").write_text(units_source)
        env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                   QQ_STD=str(ROOT / "std"))
        run(compiler, ["sync", "--json"], app, env)
        lock_path = root / "qq.lock"
        lock_text = lock_path.read_text()
        start = lock_text.index('name = "units"')
        source_start = lock_text.index('source = "path:', start)
        source_end = lock_text.index('"', source_start + len('source = "'))
        locked_source = lock_text[source_start + len('source = "'):source_end]
        locked_path = locked_source.removeprefix("path:")
        base = next((candidate for candidate in (root, app, bridge)
                     if (candidate / locked_path).resolve() == units.resolve()), None)
        if base is None:
            raise AssertionError((locked_source, units))
        alt_path = os.path.relpath(alt, base).replace(os.sep, "/")
        tampered = lock_text[:source_start] + f'source = "path:{alt_path}"' + lock_text[source_end + 1:]
        if tampered == lock_text:
            raise AssertionError("expected a different path to an identical package")
        lock_path.write_text(tampered)
        check_drift(compiler, app, env, root, lock_path.read_bytes(), bridge, units)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-workspace-targets-") as tmp:
        ran = check(args.qq.resolve(), Path(tmp).resolve())
    check_bundle_lock(args.qq.resolve())
    check_path_identity(args.qq.resolve())
    if ran:
        print("PASS workspace target builds resolve live sources with one stable lock")
    print("PASS workspace lock tracks live bundled C sources")
    print("PASS workspace lock rejects retargeted identical local packages")


if __name__ == "__main__":
    main()
