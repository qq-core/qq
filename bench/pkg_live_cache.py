"""Check the paths accepted for package cache reads and writes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def _reject_cache(qq, base, cache, error):
    app, dep = base / "app", base / "dep"
    app.mkdir()
    dep.mkdir()
    (app / "qq.toml").write_text('name="app"\n[deps]\ndep={path="../dep"}\n')
    (dep / "qq.toml").write_text('name="dep"\n')
    (dep / "lib.qq").write_text("value() int: 1\n")
    env = dict(os.environ, QQ_CACHE=str(cache), QQ_HOME=str(base / "home"),
               QQ_STD=str(ROOT / "std"), QQ_CACHE_DIR=str(base / "checks"))
    for args in (("cache", "ls", "--json"), ("cache", "clean", "--json"), ("sync", "--json")):
        p = subprocess.run([qq, *args], cwd=app, env=env, text=True, capture_output=True, timeout=30)
        if p.returncode != 1 or p.stderr or not json.loads(p.stdout).get("err", "").startswith(error):
            raise AssertionError((cache, args, p))
        if (app / "qq.lock").exists():
            raise AssertionError((cache, args, "unexpected lockfile"))


def _local_cache(qq, base):
    if os.name == "nt":
        drive = Path.cwd().drive
        if len(drive) == 2 and drive[1] == ":":
            _reject_cache(qq, base, f"{drive}relative-cache", "cache_ambiguous_path:")
        return
    for kind in ("root", "parent", "sha256", "double_slash"):
        case = base / kind
        target = case / "real"
        target.mkdir(parents=True)
        cache = case / "cache"
        if kind == "root":
            cache.symlink_to(target, target_is_directory=True)
        elif kind == "parent":
            linked = case / "linked"
            linked.symlink_to(target, target_is_directory=True)
            cache = linked / "cache"
        elif kind == "sha256":
            cache.mkdir()
            (cache / "sha256").symlink_to(target, target_is_directory=True)
        else:
            (target / "cache").mkdir()
            link = Path("/tmp") / f"qq-cache-share-{base.name}"
            link.symlink_to(target, target_is_directory=True)
            cache = Path(f"//tmp/{link.name}/cache")
        try:
            _reject_cache(qq, case, cache, "symlink:")
        finally:
            if kind == "double_slash":
                link.unlink()
        expected = [target / "cache"] if kind == "double_slash" else []
        if list(target.iterdir()) != expected or (expected and list(expected[0].iterdir())):
            raise AssertionError((kind, "cache command changed the target"))


def registry_cache_fixture(base):
    registry = base / "registry"
    package = registry / "pkgs/dep-1.0.0"
    app = base / "app"
    (registry / "index").mkdir(parents=True)
    (package / "src").mkdir(parents=True)
    (app / "src").mkdir(parents=True)
    (package / "qq.toml").write_text('name="dep"\nversion="1.0.0"\nsrc="src"\n')
    (package / "src/lib.qq").write_text("value() int: 42\n")
    (registry / "index/dep.toml").write_text(
        '[[version]]\nnum="1.0.0"\nsource="dir:pkgs/dep-1.0.0"\n'
    )
    (app / "qq.toml").write_text('name="app"\n[deps]\ndep="1.0.0"\n')
    (app / "src/main.qq").write_text("import dep\nmain() int: dep.value()\n")
    cache = base / "storage/cache"
    config = dict(os.environ, QQ_CACHE=str(cache), QQ_HOME=str(base / "home"),
                  QQ_STD=str(ROOT / "std"), QQ_REGISTRY=registry.as_uri(), QQ_NO_CACHE="1")
    return app, cache, config


def cache_path_rejections(qq, qqc, base):
    if os.name == "nt" and len(Path.cwd().drive) != 2:
        return
    app, cache, setup = registry_cache_fixture(base)
    storage = cache.parent
    synced = subprocess.run([qq, "sync", "--json"], cwd=app, env=setup,
                            text=True, capture_output=True, timeout=30)
    if synced.returncode != 0 or synced.stderr:
        raise AssertionError(synced)
    bad_paths = []
    if os.name != "nt":
        alias = base / "linked"
        alias.symlink_to(storage, target_is_directory=True)
        bad_paths.append((str(alias / "cache"), "symlink:"))
        missing = base / "missing-cache-parent"
        bad_paths.append((str(missing / ".." / "storage" / "cache"), "not_dir:"))
    if os.name == "nt":
        bad_paths.append((Path.cwd().drive + "relative-cache", "cache_ambiguous_path:"))
    for cache_path, error in bad_paths:
        env = dict(setup, QQ_CACHE=cache_path)
        for compiler in qq, qqc:
            checked = subprocess.run([compiler, "check", "--json", "src/main.qq"], cwd=app,
                                     env=env, text=True, capture_output=True, timeout=30)
            output = checked.stdout + checked.stderr
            if checked.returncode != 1 or error not in output:
                raise AssertionError((compiler, cache_path, checked))


def cache_macos_alias(qq, qqc):
    if sys.platform != "darwin":
        return
    ls = ("cache", "ls", "--json")
    clean = ("cache", "clean", "--json")
    sync = ("sync", "--json")
    check_package = ("check", "--json", "src/main.qq")

    for root, alias in (("/tmp", "/tmp"), ("/var", "/var/tmp")):
        with tempfile.TemporaryDirectory(prefix="qq-cache-alias-", dir=f"/private{alias}") as folder:
            physical = Path(folder)
            app, cache, env = registry_cache_fixture(physical)
            env["QQ_CACHE"] = f"{alias}/{physical.name}/{cache.relative_to(physical)}"

            def run(compiler, args, config=env, cwd=app):
                return subprocess.run([compiler, *args], cwd=cwd, env=config, text=True,
                                      capture_output=True, timeout=30)

            for args in (ls, sync):
                result = run(qq, args)
                if result.returncode != 0 or result.stderr:
                    raise AssertionError(result)
            for compiler in qq, qqc:
                checked = run(compiler, check_package)
                if checked.returncode or not json.loads(checked.stdout)["ok"]:
                    raise AssertionError(checked)
                # Keep the bare aliases read-only and leave existing system caches alone.
                if not os.path.lexists(f"/private{root}/sha256"):
                    for spelling in (root, "/" + root):
                        missing = run(compiler, check_package, dict(env, QQ_CACHE=spelling))
                        if missing.returncode != 1:
                            raise AssertionError(missing)
                        if "cache_missing" not in missing.stdout + missing.stderr:
                            raise AssertionError(missing)

            cleaned = run(qq, clean)
            if cleaned.returncode != 0 or cleaned.stderr:
                raise AssertionError(cleaned)
            if root != "/tmp":
                continue
            outside = physical / "outside"
            outside.mkdir()
            linked = physical / "linked"
            linked.symlink_to(outside, target_is_directory=True)
            bad_env = dict(env, QQ_CACHE=f"{alias}/{physical.name}/linked/cache")
            for args in (ls, clean, sync):
                rejected = run(qq, args, bad_env)
                if rejected.returncode != 1 or rejected.stderr:
                    raise AssertionError(rejected)
                if not json.loads(rejected.stdout).get("err", "").startswith("symlink:"):
                    raise AssertionError(rejected)
            for compiler in qq, qqc:
                rejected = run(compiler, check_package, bad_env)
                if rejected.returncode != 1:
                    raise AssertionError(rejected)
                if "symlink:" not in rejected.stdout + rejected.stderr:
                    raise AssertionError(rejected)
            if list(outside.iterdir()):
                raise AssertionError(("cache path changed", outside))


def check_cache(qq, qqc):
    with tempfile.TemporaryDirectory(prefix="qq-cache-links-") as folder:
        _local_cache(qq, Path(folder).resolve())
    with tempfile.TemporaryDirectory(prefix="qq-cache-path-rejections-") as folder:
        cache_path_rejections(qq, qqc, Path(folder).resolve())
    cache_macos_alias(qq, qqc)
