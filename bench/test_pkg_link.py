#!/usr/bin/env python3
"""Check declared link metadata, transitive native linking, and pkg-config filtering."""
import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from pkg_link_cases import (
    ROOT, check_bundled_paths, check_dependency_grants, check_manifests, config_session, link_directory, link_env, run,
    workspace_session,
)
from pkg_workspace_cases import require_cases


def refresh_lock(qq, app, env, previous):
    lock = app / "qq.lock"
    changed = run(qq, ["sync", "--json"], app, env)
    snapshot = lock.read_bytes()
    if not json.loads(changed.stdout)["ok"] or snapshot == previous:
        raise AssertionError(("bundle change did not update the pin", changed.stdout))
    locked = run(qq, ["sync", "--locked", "--json"], app, env)
    if not json.loads(locked.stdout)["ok"] or lock.read_bytes() != snapshot:
        raise AssertionError(("locked sync changed the pin", locked.stdout))
    return snapshot


def check_sqlite(qq, qqc):
    with link_directory("qq-link-") as root:
        app = root / "app with spaces"
        lib = root / "db with spaces"
        app.mkdir()
        lib.mkdir()
        (app / "src").mkdir()
        (lib / "src").mkdir()
        (lib / "include headers").mkdir()
        (lib / "src" / "qq_bridge.c").write_text(
            '#if !defined(__STDC_VERSION__) || __STDC_VERSION__ < 201112L\n#error C11 required\n#endif\n'
            '#ifndef __OPTIMIZE__\n#error optimized bundle compile required\n#endif\n'
            '#include "qq_bridge.h"\nint qq_bridge_value(void) { return 7; }\n'
        )
        (lib / "include headers" / "qq_bridge.h").write_text("int qq_bridge_value(void);\n")
        marker = root / "build-script-ran"
        (lib / "build.rs").write_text(f'#!/bin/sh\ntouch "{marker}"\n')
        (lib / "build.rs").chmod(0o755)
        env = link_env(root)
        (app / "qq.toml").write_text(
            'name = "link-app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
            '[deps]\ndb = { path = "../db with spaces" }\n[allow-unsafe]\ndb = ["extern"]\n'
        )
        (lib / "qq.toml").write_text(
            'name = "db"\nversion = "0.1.0"\n[link]\npkg_config = ["sqlite3"]\n'
            'c_sources = ["src/qq_bridge.c"]\ninclude_dirs = ["include headers"]\n'
        )
        (app / "src" / "main.qq").write_text(
            'extern "sqlite3_libversion_number" sqlite_version() i32 uses io\n'
            'extern "qq_bridge_value" bridge_value() i32 uses io\n'
            'main() i32 uses io mem:\n'
            ' if sqlite_version() < 3_000_000: return 1\n'
            ' if bridge_value() != 7: return 2\n'
            ' 0\n'
        )

        synced = json.loads(run(qq, ["sync", "--json"], app, env).stdout)
        if synced["ok"] is not True or synced["n"] != 1:
            raise AssertionError(synced)
        verified = json.loads(run(qq, ["pkg-verify", "--json"], app, env).stdout)
        if verified != {"ok": True, "n": 1}:
            raise AssertionError(verified)
        safety = json.loads(run(qq, ["safety", "--json", "src/main.qq"], app, env).stdout)
        if not safety["ok"] or safety["extern"] < 1:
            raise AssertionError(safety)
        if safety["native_link"] != [{
            "package": "db", "libs": [], "pkg_config": ["sqlite3"], "search": [],
            "c_sources": ["src/qq_bridge.c"], "include_dirs": ["include headers"],
        }]:
            raise AssertionError(safety)
        if safety["root_unsafe_blocks"] != 0 or safety["possible_leaks"] != 0:
            raise AssertionError(safety)
        if marker.exists():
            raise AssertionError("package manager executed build.rs")
        output = app / "linked-app"
        run(qq, ["build", "-t", "native", "-o", str(output)], app, env)
        run(output, [], app, env)
        stage0_output = app / "linked-stage0"
        run(qqc, ["build", "-t", "native", "-o", str(stage0_output), "src/main.qq"], app, env)
        run(stage0_output, [], app, env)
        run(qq, ["vendor", "--json"], app, env)
        vendored = app / "vendor" / "db"
        if not all((vendored / path).is_file() for path in ("src/qq_bridge.c", "include headers/qq_bridge.h")):
            raise AssertionError(vendored)
        (vendored / "src/qq_bridge.c").write_text("int changed(void) { return 0; }\n")
        bad_vendor = run(qq, ["pkg-verify", "--json"], app, env, 1)
        if json.loads(bad_vendor.stdout)["bad"][0]["err"] != "vendor_drift:db":
            raise AssertionError(bad_vendor.stdout)
        shutil.copyfile(lib / "src/qq_bridge.c", vendored / "src/qq_bridge.c")
        if not json.loads(run(qq, ["pkg-verify", "--json"], app, env).stdout)["ok"]:
            raise AssertionError("restored vendor failed verification")
        shutil.rmtree(app / "vendor")
        lock = (app / "qq.lock").read_bytes()
        (lib / "include headers" / "qq_bridge.h").write_text(
            "int qq_bridge_value(void);\nint header_changed(void);\n"
        )
        header_lock = refresh_lock(qq, app, env, lock)
        (lib / "src" / "qq_bridge.c").write_text(
            '#include "qq_bridge.h"\nint qq_bridge_value(void) { return 8; }\n'
        )
        refresh_lock(qq, app, env, header_lock)
        for compiler, name in ((qq, "selfhost"), (qqc, "stage0")):
            live_output = app / f"live-{name}"
            args = ["build", "-t", "native", "-o", str(live_output)]
            if compiler == qqc:
                args.append("src/main.qq")
            run(compiler, args, app, env)
            run(live_output, [], app, env, 2)
        if marker.exists():
            raise AssertionError("build, vendor or sync executed build.rs")


def check_workspace(qq):
    with link_directory("qq-link-workspace-") as root:
        app = root / "apps" / "app"
        app.mkdir(parents=True)
        (root / "qq.toml").write_text('[workspace]\nmembers = ["apps/app"]\n')
        (app / "qq.toml").write_text(
            'name = "workspace-link"\nversion = "0.1.0"\nentry = "main.qq"\n'
            '[link]\npkg_config = ["sqlite3"]\n'
        )
        (app / "main.qq").write_text(
            'extern "sqlite3_libversion_number" sqlite_version() i32 uses io\n'
            'main() i32 uses io mem:\n'
            ' if sqlite_version() < 3_000_000: return 1\n'
            ' 0\n'
        )
        env = link_env(root)
        verified = json.loads(run(qq, ["pkg-verify", "--json"], app, env).stdout)
        if verified != {"ok": True, "n": 0}:
            raise AssertionError(verified)
        output = app / "workspace-linked"
        run(qq, ["build", "-t", "native", "-o", str(output)], app, env)
        run(output, [], app, env)

    with link_directory("qq-link-workspace-transitive-") as root:
        app = root / "apps" / "app"
        middle = root / "libs" / "middle"
        leaf = root / "libs" / "leaf"
        for package in (app, middle, leaf):
            package.mkdir(parents=True)
        (root / "qq.toml").write_text(
            '[workspace]\nmembers = ["apps/app", "libs/middle", "libs/leaf"]\n'
        )
        (app / "qq.toml").write_text(
            'name = "transitive-link-app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
            '[deps]\nmiddle = { path = "../../libs/middle" }\n[allow-unsafe]\nleaf = ["extern"]\n'
        )
        (middle / "qq.toml").write_text(
            'name = "middle"\nversion = "0.1.0"\n'
            '[deps]\nleaf = { path = "../leaf" }\n'
        )
        (leaf / "qq.toml").write_text('name = "leaf"\nversion = "0.1.0"\n')
        (app / "src").mkdir()
        source = app / "src" / "main.qq"
        source.write_text(
            'import middle\n'
            'extern "sqlite3_libversion_number" sqlite_version() i32 uses io\n'
            'main() i32 uses io mem:\n'
            ' if sqlite_version() < 3_000_000: return 1\n'
            ' if middle.value() != 8: return 2\n'
            ' 0\n'
        )
        (middle / "lib.qq").write_text("import leaf\nvalue() int: leaf.value()\n")
        leaf_source = leaf / "lib.qq"
        leaf_source.write_text("value() int: 7\n")
        env = link_env(root)
        synced = json.loads(run(qq, ["sync", "--json"], app, env).stdout)
        if not synced["ok"] or synced["n"] != 2:
            raise AssertionError(synced)
        leaf_source.write_text("value() int: 8\n")
        (leaf / "qq.toml").write_text(
            'name = "leaf"\nversion = "0.1.0"\n[link]\npkg_config = ["sqlite3"]\n'
        )
        output = app / "relative-linked"
        run(qq, ["build", "-t", "native", "-o", str(output), "src/main.qq"], app, env)
        run(output, [], app, env)
        absolute_output = app / "absolute-linked"
        run(qq, ["build", "-t", "native", "-o", str(absolute_output), str(source)], root, env)
        run(absolute_output, [], app, env)


def check_test_roots(qq):
    with link_directory("qq-link-test-roots-") as root:
        env = link_env(root)
        files = []
        for name in ("one", "two"):
            project = root / name
            (project / "src").mkdir(parents=True)
            (project / "qq.toml").write_text(
                f'name = "{name}"\nversion = "0.1.0"\n[link]\npkg_config = ["sqlite3"]\n'
            )
            source = project / "src" / "main.qq"
            source.write_text(
                'extern "sqlite3_libversion_number" sqlite_version() i32 uses io\n'
                'version_ok() bool uses io mem: sqlite_version() >= 3_000_000\n'
                'test "native test root receives link metadata":\n'
                ' assert(version_ok())\n'
            )
            files.append(str(source))
        result = run(qq, ["test", "--json", "-t", "native", *files], root, env=env)
        require_cases(result, files, "native test root receives link metadata")

    with link_directory("qq-link-test-c-source-cache-") as root:
        (root / "include").mkdir()
        env = link_env(root)
        (root / "main.qq").write_text(
            'extern "getpid" process_id() i32 uses io\n'
            'test "native driver uses bundled C source": assert(process_id() == 19)\n'
        )
        (root / "qq.toml").write_text('name = "cached-link-test"\nversion = "0.1.0"\n')
        initial = run(qq, ["test", "--json", "-t", "native", "main.qq"], root, env, 1)
        report = json.loads(initial.stdout)
        if report["total"] != 1 or report["failed"] != 1:
            raise AssertionError(report)
        if report["cases"][0]["name"] != "native driver uses bundled C source":
            raise AssertionError(report)
        (root / "bridge.c").write_text('#include "bridge.h"\nint getpid(void) { return 19; }\n')
        (root / "include" / "bridge.h").write_text("int getpid(void);\n")
        (root / "qq.toml").write_text(
            'name = "cached-link-test"\nversion = "0.1.0"\n'
            '[link]\nc_sources = ["bridge.c"]\ninclude_dirs = ["include"]\n'
        )
        result = run(qq, ["test", "--json", "-t", "native", "main.qq"], root, env)
        require_cases(result, ["main.qq"], "native driver uses bundled C source")


def check_unlocked(qq, qqc):
    with link_directory("qq-link-unlocked-") as root:
        app = root / "app"
        dep = root / "dep"
        app.mkdir()
        dep.mkdir()
        env = link_env(root)
        (app / "qq.toml").write_text(
            'name = "unlocked-app"\nversion = "0.1.0"\nentry = "main.qq"\n[deps]\ndep = { path = "../dep" }\n'
            '[allow-unsafe]\ndep = ["extern"]\n'
        )
        (dep / "qq.toml").write_text(
            'name = "dep"\nversion = "0.1.0"\n[link]\nlibs = ["sqlite3"]\n'
        )
        (app / "main.qq").write_text("main() int: 0\n")
        p = run(qq, ["build", "-t", "native", "-o", str(root / "unlocked")], app, env, 1)
        if "missing_lock" not in p.stderr:
            raise AssertionError(p.stderr)
        run(qq, ["sync", "--json"], app, env)
        lock = app / "qq.lock"
        text = lock.read_text()
        if 'name = "dep"' not in text:
            raise AssertionError(text)
        lock.write_text(text.replace('name = "dep"', 'name = "other"', 1))
        for tool, tail in ((qq, []), (qqc, ["main.qq"])):
            args = ["build", "-t", "native", "-o", str(root / f"missing-{tool.name}")]
            p = run(tool, args + tail, app, env, 1)
            if "not_locked:dep" not in p.stdout + p.stderr:
                raise AssertionError((tool, p.stdout, p.stderr))


def check_dev_link(qq):
    with link_directory("qq-link-dev-dep-") as root:
        app = root / "apps" / "app"
        fixture = root / "tools" / "fixture"
        app.mkdir(parents=True)
        fixture.mkdir(parents=True)
        env = link_env(root)
        (root / "qq.toml").write_text(
            '[workspace]\nmembers = ["apps/app", "tools/fixture"]\n'
        )
        (app / "qq.toml").write_text(
            'name = "dev-link-app"\nversion = "0.1.0"\nentry = "main.qq"\n'
            '[dev-deps]\nfixture = { path = "../../tools/fixture" }\n[allow-unsafe]\nfixture = ["extern"]\n'
        )
        (app / "main.qq").write_text("main() int: 0\n")
        (fixture / "qq.toml").write_text(
            'name = "fixture"\nversion = "0.1.0"\n'
            '[link]\npkg_config = ["untrusted"]\n'
        )
        (fixture / "src").mkdir()
        (fixture / "src" / "lib.qq").write_text("fixture() int: 1\n")
        run(qq, ["sync", "--json"], app, env)
        verified = json.loads(run(qq, ["pkg-verify", "--json"], app, env).stdout)
        if verified != {"ok": True, "n": 1}:
            raise AssertionError(verified)
        fake_bin = root / "fake-bin"
        fake_bin.mkdir()
        marker = root / "pkg-config-ran"
        fake_pkg_config = fake_bin / "pkg-config"
        fake_pkg_config.write_text(
            f'#!/bin/sh\ntouch "{marker}"\nprintf "%s\\n" "-Wl,--whole-archive"\n'
        )
        fake_pkg_config.chmod(0o755)
        build_env = dict(env, PATH=f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
        output = app / "plain-build"
        run(qq, ["build", "-t", "native", "-o", str(output)], app, build_env)
        run(output, [], app, build_env)
        if marker.exists():
            raise AssertionError("ordinary build queried a dev-only link dependency")
        run(qq, ["pkg-verify", "--json"], app, build_env)
        default = json.loads(run(qq, ["safety", "--json"], app, build_env).stdout)
        if "native_link" in default or default["reachable_externs"]:
            raise AssertionError(default)
        (app / "probe.qq").write_text(
            'import fixture\n'
            'extern "fixture_version" version() i32 uses io\n'
            'main() int: 0\n'
            'test "uses the test library": assert(fixture.fixture() == 1 && version() > 0)\n'
        )
        args = ["safety", "--tests", "--json", "probe.qq"]
        report = json.loads(run(qq, args, app, build_env).stdout)
        if report["native_link"] != [
            {"package": "fixture", "libs": [], "pkg_config": ["untrusted"], "search": [],
             "c_sources": [], "include_dirs": []}
        ]:
            raise AssertionError(report)
        if [item["c_name"] for item in report["reachable_externs"]] != ["fixture_version"]:
            raise AssertionError(report)
        plain = run(qq, ["safety", "--tests", "probe.qq"], app, build_env)
        if 'reachable_extern=1 ' not in plain.stdout or '"package":"fixture"' not in plain.stdout:
            raise AssertionError(plain.stdout)
        other = str(fixture / "src" / "lib.qq")
        helper = app / "src" / "helper.qq"
        helper.parent.mkdir()
        helper.write_text("value() int: 7\n")
        for flags, entry in (([], "main.qq"), (["--tests"], "probe.qq")):
            audit = ["safety", "--json", *flags]
            same = json.loads(run(qq, [*audit, entry, str(helper)], app, build_env).stdout)
            if same.get("native_link") != (report if flags else default).get("native_link"):
                raise AssertionError(same)
            for sources in ([entry, other], [other, entry]):
                mixed = run(qq, [*audit, *sources], app, build_env, 2)
                rejected = json.loads(mixed.stdout)
                if "one project" not in rejected["errors"][0]["msg"]:
                    raise AssertionError(mixed)
                if not flags:
                    live = subprocess.run([qq, "serve", *sources], input="safety\nc\nsafety\n", cwd=app, env=build_env,
                                          text=True, capture_output=True, timeout=20, check=True)
                    first, checked, last = map(json.loads, live.stdout.splitlines())
                    if live.stderr or not checked["ok"] or first != rejected or last != rejected:
                        raise AssertionError(live)
        if os.name != "nt":
            workspace_session(qq, root, app, build_env)
        manifest = app / "qq.toml"
        manifest.write_text(manifest.read_text().split("[allow-unsafe]")[0])
        denied = json.loads(run(qq, args, app, build_env, 1).stdout)
        if denied["ok"] or denied["link_error"] != "link_requires_extern:fixture":
            raise AssertionError(denied)
        if marker.exists():
            raise AssertionError("a static test audit executed pkg-config")


def check_config_flags(qq, qqc):
    with link_directory("qq-link-flags-") as root:
        env = link_env(root)
        (root / "qq.toml").write_text('[link]\npkg_config = ["untrusted"]\n')
        (root / "src").mkdir()
        (root / "src" / "main.qq").write_text("main() int: 0\n")
        fake_bin = root / "fake-bin"
        fake_bin.mkdir()
        fake_pkg_config = fake_bin / "pkg-config"
        marker = root / "pkg-config-ran"
        fake_pkg_config.write_text(
            f'#!/bin/sh\ntouch "{marker}"\nprintf "%s\\n" "-Wl,--whole-archive"\n'
        )
        fake_pkg_config.chmod(0o755)
        bad_env = dict(env, PATH=f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
        run(qq, ["pkg-verify", "--json"], root, bad_env)
        safety = json.loads(run(qq, ["safety", "--json", "src/main.qq"], root, bad_env).stdout)
        if safety["native_link"][0]["pkg_config"] != ["untrusted"]:
            raise AssertionError(safety)
        if safety["native_link"][0]["c_sources"] != [] or safety["native_link"][0]["include_dirs"] != []:
            raise AssertionError(safety)
        if os.name != "nt":
            config_session(qq, root, bad_env, safety)
        if marker.exists():
            raise AssertionError("a static audit executed pkg-config")
        p = run(qq, ["build", "-t", "native", "-o", str(root / "bad")], root, bad_env, 1)
        if "link_pkg_config_unsupported:-Wl,--whole-archive" not in p.stderr:
            raise AssertionError(p.stderr)
        if not marker.exists():
            raise AssertionError("build did not query pkg-config")

        marker.unlink()
        (root / "bridge.c").write_text("int bridge(void) { return 0; }\n")
        for field, name in (("pkg_config", "db.pc"), ("pkg_config_headers", "db.Pc")):
            (root / "qq.toml").write_text(f'[link]\nc_sources = ["bridge.c"]\n{field} = ["{name}"]\n')
            error = f"link_bad_{field}:{name}"
            for cmd in (["pkg-verify", "--json"], ["safety", "--json", "src/main.qq"]):
                result = run(qq, cmd, root, bad_env, 1)
                if error not in result.stdout:
                    raise AssertionError((cmd, result.stdout))
            for driver in (qq, qqc):
                result = run(driver, ["build", "-t", "native", "-o", str(root / "bad")], root, bad_env, 1)
                if marker.exists() or error not in result.stderr:
                    raise AssertionError((driver, field, result.stderr))


def check(qq: Path, qqc: Path) -> None:
    pkg_config = shutil.which("pkg-config")
    has_sqlite = bool(
        pkg_config
        and subprocess.run([pkg_config, "--exists", "sqlite3"], check=False, capture_output=True).returncode == 0
    )
    if has_sqlite:
        check_sqlite(qq, qqc)
        check_workspace(qq)
        check_test_roots(qq)
    else:
        print("SKIP transitive SQLite link requires pkg-config sqlite3")

    check_manifests(qq)
    check_bundled_paths(qq)
    check_dependency_grants(qq)
    check_unlocked(qq, qqc)
    check_dev_link(qq)
    check_config_flags(qq, qqc)

    from test_pkg_config_fallback import check as check_fallback
    from test_pkg_bundle_edges import check as check_bundle_edges
    from test_pkg_static_link_order import check as check_static_link_order

    check_fallback(qq)
    check_bundle_edges(qq, qqc)
    check_static_link_order(qq, qqc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    check(args.qq.resolve(), args.qqc.resolve())
    print("PASS pkg-verify, native linking, pkg-config fallback, and bundled C sources")
