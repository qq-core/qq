#!/usr/bin/env python3
"""Regression tests for fail-closed `qq pkg-verify` integrity and lockfile checks."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from pkg_workspace_cases import expect, output

ROOT = Path(__file__).resolve().parent.parent


def _run_json(qq: Path, cwd: Path, env: dict[str, str], *args: str, code: int = 0):
    out = output(qq, cwd, env, *args, "--json", code=code)
    lines = [line for line in out.splitlines() if line.strip()]
    if len(lines) != 1:
        raise AssertionError((args, out))
    data = json.loads(lines[0])
    if data.get("ok") is not (code == 0):
        raise AssertionError((args, data))
    return data


def _verify(qq: Path, app: Path, env: dict[str, str], expected: int | str) -> None:
    if isinstance(expected, str):
        data = _run_json(qq, app, env, "pkg-verify", code=1)
        expect(data.get("err"), expected)
    else:
        expect(_run_json(qq, app, env, "pkg-verify"), {"ok": True, "n": expected})


def _make_env(base: Path) -> dict[str, str]:
    return dict(
        os.environ,
        QQ_HOME=str(base / "home"),
        QQ_CACHE=str(base / "cache"),
        QQ_STD=str((ROOT / "std").resolve()),
    )


def _write_pkg(pkg_dir: Path, name: str, body: str, deps_toml: str = "") -> None:
    (pkg_dir / "src").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "qq.toml").write_text(f'name = "{name}"\nversion = "0.1.0"\n{deps_toml}')
    (pkg_dir / "src/lib.qq").write_text(body)


def test_zero_dep_project(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-zero-") as td:
        base = Path(td)
        app = base / "app"
        app.mkdir()
        (app / "qq.toml").write_text('name = "app"\nversion = "0.1.0"\n')
        env = _make_env(base)
        _verify(qq, app, env, 0)
        expect(output(qq, app, env, "pkg-verify").strip(), "ok 0")


def test_missing_lockfile_with_deps_fails_closed(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-nolock-") as td:
        base = Path(td)
        app = base / "app"
        dep = base / "depa"
        app.mkdir()
        _write_pkg(dep, "depa", "val() uint: 1\n")
        (app / "qq.toml").write_text('name = "app"\n[deps]\ndepa = { path = "../depa" }\n')
        env = _make_env(base)
        _verify(qq, app, env, "missing_lock")
        result = subprocess.run([qq, "pkg-verify"], cwd=app, env=env, text=True, capture_output=True, timeout=30)
        if result.returncode != 1 or result.stdout.strip() or "missing_lock" not in result.stderr:
            raise AssertionError(result)


def test_unlocked_dep_added_to_manifest_fails_closed(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-unlocked-") as td:
        base = Path(td)
        app = base / "app"
        depa = base / "depa"
        depb = base / "depb"
        app.mkdir()
        _write_pkg(depa, "depa", "val() uint: 1\n")
        _write_pkg(depb, "depb", "val() uint: 2\n")
        (app / "qq.toml").write_text('name = "app"\n')
        env = _make_env(base)

        _run_json(qq, app, env, "add", "depa=path:../depa")
        _verify(qq, app, env, 1)

        (app / "qq.toml").write_text(
            'name = "app"\n[deps]\ndepa = { path = "../depa" }\ndepb = { path = "../depb" }\n'
        )
        _verify(qq, app, env, "not_locked:depb")


def test_drifted_direct_and_nested_path_dep_fails_closed(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-drift-") as td:
        base = Path(td)
        app = base / "app"
        depa = base / "depa"
        depb = base / "depb"
        app.mkdir()
        _write_pkg(depb, "depb", "val() uint: 2\n")
        _write_pkg(depa, "depa", "import depb\nval() uint: depb.val() + 1\n", '[deps]\ndepb = { path = "../depb" }\n')
        (app / "qq.toml").write_text('name = "app"\n')
        env = _make_env(base)

        _run_json(qq, app, env, "add", "depa=path:../depa")
        _verify(qq, app, env, 2)

        # Drift transitive nested path dependency.
        (depb / "src/lib.qq").write_text("val() uint: 99\n")
        _verify(qq, app, env, "drift:depb")

        # Restore depb and verify clean pass again.
        (depb / "src/lib.qq").write_text("val() uint: 2\n")
        _verify(qq, app, env, 2)

        # Drift direct path dependency.
        (depa / "src/lib.qq").write_text("import depb\nval() uint: depb.val() + 100\n")
        _verify(qq, app, env, "drift:depa")


def test_changed_source_spec_and_extra_lock_entry_and_cache_tamper(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-spec-") as td:
        base = Path(td)
        app = base / "app"
        depa = base / "depa"
        depa_alt = base / "depa_alt"
        app.mkdir()
        _write_pkg(depa, "depa", "val() uint: 1\n")
        _write_pkg(depa_alt, "depa", "val() uint: 1\n")
        (app / "qq.toml").write_text('name = "app"\n')
        env = _make_env(base)

        data = _run_json(qq, app, env, "add", "depa=path:../depa")
        sha = data["pkgs"][0]["sha256"]

        # Spec changed in qq.toml to a different path even with identical contents.
        (app / "qq.toml").write_text('name = "app"\n[deps]\ndepa = { path = "../depa_alt" }\n')
        _verify(qq, app, env, "drift:depa")

        # Restore manifest, then remove dep from qq.toml so qq.lock has an extra unreferenced package.
        (app / "qq.toml").write_text('name = "app"\n')
        _verify(qq, app, env, "lock_extra_packages")

        # Restore manifest and verify cache tamper still reports structured bad array.
        (app / "qq.toml").write_text('name = "app"\n[deps]\ndepa = { path = "../depa" }\n')
        cached_lib = base / "cache" / "sha256" / sha / "src" / "lib.qq"
        cached_lib.write_text("val() uint: 777\n")
        data = _run_json(qq, app, env, "pkg-verify", code=1)
        bad = data.get("bad")
        if data.get("n") != 1 or not isinstance(bad, list) or len(bad) != 1:
            raise AssertionError(data)
        if bad[0]["name"] != "depa" or "sha_mismatch" not in bad[0]["err"]:
            raise AssertionError(data)


def test_registry_version_drift_fails_closed(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-reg-") as td:
        base = Path(td)
        reg = base / "reg"
        (reg / "index").mkdir(parents=True)
        _write_pkg(reg / "dist/leaf", "leaf", "val() uint: 1\n")
        (reg / "index/leaf.toml").write_text('[[version]]\nnum="0.1.0"\nsource="dir:dist/leaf"\ndeps=[]\n')
        app = base / "app"
        app.mkdir()
        (app / "qq.toml").write_text('name = "app"\n')
        env = dict(_make_env(base), QQ_REGISTRY=reg.as_uri())

        _run_json(qq, app, env, "add", "leaf@0.1.0")
        _verify(qq, app, env, 1)

        # Bump manifest version constraint while qq.lock still pins 0.1.0.
        (app / "qq.toml").write_text('name = "app"\n[deps]\nleaf = "0.2.0"\n')
        _verify(qq, app, env, "drift:leaf")


def test_missing_manifest_fails_closed(qq: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-pkg-verify-nomanifest-") as td:
        base = Path(td)
        empty = base / "empty"
        empty.mkdir()
        env = _make_env(base)
        _verify(qq, empty, env, "no_qq_toml")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    test_zero_dep_project(qq)
    test_missing_lockfile_with_deps_fails_closed(qq)
    test_unlocked_dep_added_to_manifest_fails_closed(qq)
    test_drifted_direct_and_nested_path_dep_fails_closed(qq)
    test_changed_source_spec_and_extra_lock_entry_and_cache_tamper(qq)
    test_registry_version_drift_fails_closed(qq)
    test_missing_manifest_fails_closed(qq)
    print("PASS pkg-verify fail-closed lockfile, manifest, and path drift checks")


if __name__ == "__main__":
    main()
