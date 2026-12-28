#!/usr/bin/env python3
"""Check bundled C archive linkage and sensitive-input rejection in both compilers."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from bundled_c_fixture import check_bundled_c_library, require
from pkg_link_cases import ROOT, link_directory
from seed_fixture import seed_copy
from test_pkg_bundle_mingw import bundle_stage_roots


def invoke(tool, args, cwd, env):
    return subprocess.run([str(tool), *args], cwd=cwd, env=env, text=True,
                          capture_output=True, timeout=60)


def settings(root):
    return dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                QQ_STD=str(ROOT / "std"))


def require_empty(directory):
    if entries := list(directory.iterdir()):
        raise AssertionError(entries)


def staticlib_bundle(qq, qqc):
    cc = shutil.which("cc") or shutil.which("clang")
    require(cc, "a C compiler is required for the C-ABI library consumer")
    for tool, name in ((qq, "selfhost"), (None, "stage0")):
        with link_directory(f"qq-link-bundle-{name}-") as test_root:
            tool = seed_copy(test_root, qqc, forward_to=qq) if tool is None else tool
            root = test_root / "package"
            check_bundled_c_library(tool, cc, root, settings(root))


def save_temps_scope(qq, qqc):
    clang = shutil.which("clang")
    require(clang, "clang is required to inspect compiler arguments")
    with link_directory("qq-link-save-temp-scope-") as harness:
        for initial_tool, name in ((qq, "selfhost"), (None, "stage0")):
            test_root = harness / name
            test_root.mkdir()
            tool = initial_tool or seed_copy(test_root, qqc, forward_to=qq)
            root = test_root / "package"
            (root / "src").mkdir(parents=True)
            (root / ".env-cache").mkdir()
            (root / ".env-cache/marker").write_text("private marker\n")
            temp_dir = root / "tmp=stage"
            temp_dir.mkdir()
            manifest = root / "qq.toml"
            manifest.write_text('name = "save-temp-scope"\nversion = "0.1.0"\n')
            source = root / "src/main.qq"
            source.write_text("main() int: 0\n")
            fake_bin = test_root / "bin"
            fake_bin.mkdir()
            log = test_root / "clang-args.log"
            env_log = test_root / "clang-env.log"
            stage_modes = test_root / "stage-modes.log"
            wrapper = fake_bin / "clang"
            wrapper.write_text(
                f'#!/bin/sh\nprintf "%s\\n" "__QQ_CALL__" >> "{log}"\n'
                f'printf "%s\\n" "$@" >> "{log}"\nexec "{clang}" "$@"\n'
            )
            if os.name == "posix":
                wrapper.write_text(
                    f'#!/bin/sh\nprintf "%s\\n" "__QQ_CALL__" >> "{log}"\n'
                    f'printf "%s\\n" "$@" >> "{log}"\n'
                    f'printf "__QQ_ENV__%s|%s|%s\\n" "${{TMPDIR-}}" "${{TMP-}}" "${{TEMP-}}" >> "{env_log}"\n'
                    'for arg in "$@"; do last="$arg"; done\n'
                    'case "$last" in *.o) dir=$(dirname "$last"); '
                    f'mode=$(stat -c %a "$dir" 2>/dev/null || stat -f %Lp "$dir"); '
                    f'parent=$(dirname "$dir"); '
                    f'parent_mode=$(stat -c %a "$parent" 2>/dev/null || stat -f %Lp "$parent"); '
                    f'printf "%s %s\\n" "$mode" "$parent_mode" >> "{stage_modes}" ;; esac\n'
                    f'exec "{clang}" "$@"\n'
                )
            wrapper.chmod(0o755)
            env = settings(test_root)
            env["TMPDIR"] = str(temp_dir)
            env["PATH"] = f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"

            def compiler_calls(log=log):
                if not log.is_file():
                    return []
                return [part.splitlines() for part in log.read_text().split("__QQ_CALL__\n")[1:]]

            plain = root / "plain"
            result = invoke(tool, ["build", "-g", "-t", "native", "-o", str(plain), "src/main.qq"], root, env)
            require(result.returncode == 0, (name, result.stdout, result.stderr))
            plain_calls = compiler_calls()
            require(plain_calls and all("-save-temps=obj" not in call for call in plain_calls), plain_calls)
            require_empty(temp_dir)
            manifest.write_text(
                'name = "save-temp-scope"\nversion = "0.1.0"\n'
                '[link]\nc_sources = ["bridge.c"]\n'
            )
            (root / "bridge.c").write_text("int bridge_value(void) { return 5; }\n")
            source.write_text(
                'extern "bridge_value" bridge_value() i32 uses io\n'
                'main() int uses io mem: if bridge_value() == 5: 0 else: 1\n'
            )
            log.unlink()
            env_log.unlink(missing_ok=True)
            bundled = root / "bundled"
            result = invoke(tool, ["build", "-g", "-t", "native", "-o", str(bundled), "src/main.qq"], root, env)
            require(result.returncode == 0, (name, result.stdout, result.stderr))
            bundle_calls = compiler_calls()
            prefix_maps = [
                arg for call in bundle_calls for arg in call
                if arg.startswith(("-ffile-prefix-map=", "-fdebug-prefix-map="))
            ]
            require(prefix_maps and all(str(temp_dir) not in arg for arg in prefix_maps), prefix_maps)
            require(all("-save-temps=obj" not in call for call in bundle_calls), bundle_calls)
            if os.name == "posix":
                modes = stage_modes.read_text().splitlines()
                require(modes and all(mode.split() == ["700", "700"] for mode in modes), modes)
            object_calls = [call for call in bundle_calls if "-c" in call and "-o" in call]
            require(object_calls, bundle_calls)
            stage_roots = bundle_stage_roots(bundle_calls)
            require(len(stage_roots) == len(object_calls), (stage_roots, object_calls))
            require(all(not (path / ".env-cache").exists() for path in stage_roots), stage_roots)
            require(all(not path.exists() for path in stage_roots), stage_roots)
            if os.name == "posix":
                child_envs = [line.removeprefix("__QQ_ENV__").split("|") for line in env_log.read_text().splitlines()]
                require(len(child_envs) == len(bundle_calls) and all(
                    values == [str(Path(call[call.index("-o") + 1]).resolve().parent)] * 3
                    for call, values in zip(bundle_calls, child_envs, strict=True)
                ), (bundle_calls, child_envs))
            if os.name == "posix":
                standard_temps = {
                    Path(path).resolve() for path in ("/tmp", "/var/tmp") if Path(path).is_dir()
                }
                for call in object_calls:
                    obj = Path(call[call.index("-o") + 1]).resolve()
                    stage_root = obj.parent.parent
                    require(stage_root.parent in standard_temps, (name, obj, standard_temps))
            require(all("-fdebug-compilation-dir=." in call for call in object_calls), object_calls)
            require(all(
                not Path(call[call.index("-c") + 1]).resolve().is_relative_to(root.resolve())
                for call in object_calls
            ), object_calls)
            require_empty(temp_dir)
            executed = subprocess.run([str(bundled)], cwd=root, env=env, capture_output=True, timeout=30)
            require(executed.returncode == 0, (name, executed.returncode, executed.stderr))
            external_temp = test_root / "external-temp"
            external_temp.mkdir()
            external_env = dict(env, TMPDIR=str(external_temp), TMP=str(external_temp), TEMP=str(external_temp))
            safe_output = root / "bundled-safe-temp"
            log.unlink()
            result = invoke(tool, ["build", "-g", "-t", "native", "-o", str(safe_output), "src/main.qq"],
                            root, external_env)
            safe_calls = compiler_calls()
            safe_roots = bundle_stage_roots(safe_calls)
            require(result.returncode == 0 and safe_roots, (name, result.stdout, result.stderr, safe_calls))
            require(not list(external_temp.iterdir()) and all(not path.exists() for path in safe_roots),
                    (name, safe_roots))
            (root / "bridge.c").write_text("int bridge_value( { }\n")
            log.unlink()
            failed = invoke(tool, ["build", "-g", "-t", "native", "-o", str(root / "failed"), "src/main.qq"],
                            root, external_env)
            failed_calls = compiler_calls()
            failed_roots = bundle_stage_roots(failed_calls)
            require(failed.returncode != 0 and failed_roots, (name, failed.stdout, failed.stderr, failed_calls))
            require(not list(external_temp.iterdir()) and all(not path.exists() for path in failed_roots),
                    (name, failed_roots))
            (root / "bridge.c").write_text("int bridge_value(void) { return 5; }\n")
            relative_temp = root / "-relative-temp"
            relative_temp.mkdir()
            relative_env = dict(env, TMPDIR="-relative-temp")
            log.unlink()
            stage_modes.unlink(missing_ok=True)
            relative_output = root / "bundled-relative-temp"
            result = invoke(tool, ["build", "-g", "-t", "native", "-o", str(relative_output), "src/main.qq"],
                            root, relative_env)
            require(result.returncode == 0, (name, result.stdout, result.stderr))
            relative_calls = compiler_calls()
            require(any("-save-temps=obj" in call for call in relative_calls) ==
                    (name == "selfhost" and os.name == "nt"), relative_calls)
            require_empty(relative_temp)
            executed = subprocess.run([str(relative_output)], cwd=root, env=relative_env,
                                      capture_output=True, timeout=30)
            require(executed.returncode == 0, (name, executed.returncode, executed.stderr))

def env_bundle_rejection(qq, qqc):
    with link_directory("qq-link-env-reject-") as root:
        (root / "src/nested").mkdir(parents=True)
        (root / "qq.toml").write_text(
            'name = "env-bundle"\nversion = "0.1.0"\n'
            '[link]\nc_sources = ["src/bridge.c"]\n'
        )
        (root / "src/bridge.c").write_text("int bridge_value(void) { return 7; }\n")
        (root / ".env-cache").mkdir()
        (root / ".env-cache/marker").write_text("private marker\n")
        (root / "src/main.qq").write_text(
            'extern "bridge_value" bridge_value() i32 uses io\n'
            'main() int uses io mem: if bridge_value() == 7: 0 else: 1\n'
        )
        env = settings(root)
        verified = invoke(qq, ["pkg-verify", "--json"], root, env)
        require(verified.returncode == 0 and json.loads(verified.stdout) == {"ok": True, "n": 0}, verified)
        for tool, name in ((qq, "qq"), (qqc, "qqc")):
            output = root / f"env-bundle-{name}"
            built = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], root, env)
            message = built.stdout + built.stderr
            require(built.returncode == 0, (name, message))
            executed = subprocess.run([str(output)], cwd=root, env=env, capture_output=True, timeout=30)
            require(executed.returncode == 0, (name, executed.returncode, executed.stderr))
        shutil.rmtree(root / ".env-cache")
        secret = root / "outside"
        secret.write_text("private marker\n")
        try:
            (root / ".env-canary").symlink_to(secret)
        except (NotImplementedError, OSError):
            pass
        else:
            verify_link = invoke(qq, ["pkg-verify", "--json"], root, env)
            require(verify_link.returncode == 1 and "symlink:" in verify_link.stdout + verify_link.stderr, verify_link)
            for tool, name in ((qq, "qq"), (qqc, "qqc")):
                output = root / f"symlink-env-bundle-{name}"
                failed = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], root, env)
                require(failed.returncode == 1 and "symlink:" in failed.stderr, (name, failed.stderr))
                require(not output.exists(), output)
            (root / ".env-canary").unlink()
        (root / "src/nested/.ENV").write_text("private marker\n")
        rejected = invoke(qq, ["pkg-verify", "--json"], root, env)
        require(rejected.returncode == 1 and json.loads(rejected.stdout) == {
            "ok": False, "err": "link_sensitive_input"
        }, rejected)
        for tool, name in ((qq, "qq"), (qqc, "qqc")):
            output = root / f"nested-env-bundle-{name}"
            failed = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], root, env)
            require(failed.returncode == 1 and "link_sensitive_input" in failed.stderr, failed)
            require(not output.exists(), output)

def dev_bundle_verify(qq):
    with link_directory("qq-link-dev-bundle-") as root:
        app = root / "app"
        dev = root / "dev"
        (app / "src").mkdir(parents=True)
        (dev / "src").mkdir(parents=True)
        (app / "qq.toml").write_text(
            'name = "dev-app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
            '[dev-deps]\ndev = { path = "../dev" }\n'
            '[allow-unsafe]\ndev = ["extern"]\n'
        )
        (app / "src/main.qq").write_text("main() int: 0\n")
        (dev / "qq.toml").write_text(
            'name = "dev"\nversion = "0.1.0"\n'
            '[link]\nc_sources = ["src/missing.c"]\n'
        )
        (dev / "src/lib.qq").write_text("value() int: 1\n")
        (dev / "src/missing.c").write_text("int dev_bundle(void) { return 1; }\n")
        (dev / "src/.ENV-canary").write_text("private marker\n")
        env = settings(root)
        synced = invoke(qq, ["sync", "--json"], app, env)
        require(synced.returncode == 0, (synced.stdout, synced.stderr))
        verified = invoke(qq, ["pkg-verify", "--json"], app, env)
        require(verified.returncode == 1 and json.loads(verified.stdout) == {
            "ok": False, "err": "link_sensitive_input"
        }, verified)


def invalid_bundle_path_rejection(qq, qqc):
    with link_directory("qq-link-path-reject-") as root:
        (root / "src").mkdir()
        (root / "include").mkdir()
        (root / "src/main.qq").write_text("main() int: 0\n")
        env = settings(root)
        for field, path in (("include_dirs", "include/"), ("include_dirs", "./"), ("c_sources", ".")):
            (root / "qq.toml").write_text(
                'name = "bad-link-path"\nversion = "0.1.0"\n'
                f'[link]\n{field} = ["{path}"]\n'
            )
            for tool, name in ((qq, "qq"), (qqc, "qqc")):
                output = root / f"bad-link-path-{name}"
                failed = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], root, env)
                message = failed.stdout + failed.stderr
                require(failed.returncode == 1 and f"link_bad_{field}:{path}" in message, (name, message))
                require(not output.exists(), (name, output))


def registry_bundle(qq, qqc):
    with link_directory("qq-registry-bundle-") as root:
        registry = root / "registry"
        package = registry / "pkgs/db-1.0.0"
        extra = registry / "pkgs/extra-1.0.0"
        app = root / "app"
        (registry / "index").mkdir(parents=True)
        (package / "src").mkdir(parents=True)
        (extra / "src").mkdir(parents=True)
        (extra / "include").mkdir()
        (app / "src").mkdir(parents=True)
        (package / "qq.toml").write_text(
            'name = "db"\nversion = "1.0.0"\nsrc = "src"\n'
            '[link]\nc_sources = ["src/db.c"]\ninclude_dirs = ["."]\n'
        )
        (package / "src/lib.qq").write_text("value() int: 7\n")
        source = package / "src/db.c"
        source.write_text(
            '#include "config.h"\n#include <stdlib.h>\n#include <string.h>\n'
            'int db_value(void) { return PKG_VALUE; }\n'
            'int db_source_path_clean(void) { const char *expected = getenv("QQ_EXPECT_SOURCE"); '
            'return expected && strcmp(__FILE__, expected) == 0; }\n'
        )
        (package / "config.h").write_text("#define PKG_VALUE 7\n")
        (extra / "qq.toml").write_text(
            'name = "extra"\nversion = "1.0.0"\nsrc = "src"\n'
            '[link]\nc_sources = ["src/extra.c"]\ninclude_dirs = ["include"]\n'
        )
        (extra / "src/lib.qq").write_text("value() int: 13\n")
        (extra / "src/extra.c").write_text(
            '#include "config.h"\nint extra_value(void) { return PKG_VALUE; }\n'
        )
        (extra / "include/config.h").write_text("#define PKG_VALUE 13\n")
        (registry / "index/db.toml").write_text(
            '[[version]]\nnum = "1.0.0"\nsource = "dir:pkgs/db-1.0.0"\n'
        )
        (registry / "index/extra.toml").write_text(
            '[[version]]\nnum = "1.0.0"\nsource = "dir:pkgs/extra-1.0.0"\n'
        )
        (app / "qq.toml").write_text(
            'name = "app"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
            '[deps]\ndb = "1.0.0"\nextra = "1.0.0"\n'
            '[allow-unsafe]\ndb = ["extern"]\nextra = ["extern"]\n'
        )
        (app / "src/main.qq").write_text(
            'extern "db_value" db_value() i32 uses io\n'
            'extern "db_source_path_clean" db_source_path_clean() i32 uses io\n'
            'extern "extra_value" extra_value() i32 uses io\n'
            'main() int uses io mem:\n'
            ' if db_value() != 7 || extra_value() != 13 || db_source_path_clean() != 1: return 1\n 0\n'
        )
        cache = root / "cache"
        env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(cache),
                   QQ_STD=str(ROOT / "std"), QQ_REGISTRY=registry.as_uri(), QQ_EXPECT_SOURCE="src/db.c")
        synced = invoke(qq, ["sync", "--json"], app, env)
        require(synced.returncode == 0 and json.loads(synced.stdout)["n"] == 2, synced)
        lock = (app / "qq.lock").read_text()
        match = re.search(r'(?ms)^\[\[pkg\]\]\nname = "db".*?^sha256 = "([0-9a-f]{64})"$', lock)
        require(match, lock)
        cached = cache / "sha256" / match.group(1)
        pinned_source = cached / "src/db.c"
        original = pinned_source.read_bytes()
        pinned_source.write_text("int db_value(void) { return 9; }\n")
        drift = invoke(qq, ["pkg-verify", "--json"], app, env)
        require(drift.returncode == 1 and "sha_mismatch" in drift.stdout, drift)
        pinned_source.write_bytes(original)
        verified = invoke(qq, ["pkg-verify", "--json"], app, env)
        require(verified.returncode == 0 and json.loads(verified.stdout) == {"ok": True, "n": 2}, verified)
        relative_tmp = app / "-bundle-tmp"
        equals_tmp = app / "bundle=temp"
        relative_tmp.mkdir()
        equals_tmp.mkdir()
        temp_cases = [("relative", "-bundle-tmp"), ("equals", str(equals_tmp))]
        for tool, name in ((qq, "qq"), (qqc, "qqc")):
            for temp_name, temp_path in temp_cases:
                build_env = dict(env, TMPDIR=temp_path)
                output = app / f"linked-{name}-{temp_name}"
                built = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], app, build_env)
                require(built.returncode == 0, (name, temp_name, built.stdout, built.stderr))
                data = output.read_bytes()
                require(b"src/db.c" in data, f"{name} did not preserve a stable __FILE__ value")
                require(b"qq_bundle" not in data and b"qq-bundle-" not in data, "staged path leaked through __FILE__")
                executed = subprocess.run([str(output)], cwd=app, env=build_env, capture_output=True, timeout=30)
                require(executed.returncode == 0, (name, temp_name, executed.returncode, executed.stderr))

        reader = shutil.which("readelf") or shutil.which("llvm-readelf")
        if reader:
            for tool, name in ((qq, "qq"), (qqc, "qqc")):
                debug = app / f"debug-bundle-{name}"
                built = invoke(tool, ["build", "-g", "-t", "native", "-o", str(debug), "src/main.qq"], app, env)
                require(built.returncode == 0, (name, built.stdout, built.stderr))
                lines = subprocess.run([reader, "--debug-dump=decodedline", str(debug)],
                                       text=True, capture_output=True, timeout=30)
                require(lines.returncode == 0 and "db.c" in lines.stdout, (name, lines.stderr))
                require("qq_bundle" not in lines.stdout and "qq-bundle" not in lines.stdout, lines.stdout)
        vendored = invoke(qq, ["vendor", "--json"], app, env)
        require(vendored.returncode == 0 and json.loads(vendored.stdout) == {"ok": True, "n": 2}, vendored)
        shutil.rmtree(cache)
        shutil.rmtree(registry)
        offline = dict(env)
        offline.pop("QQ_REGISTRY", None)
        for tool in qq, qqc:
            output = app / f"offline-{Path(tool).name}"
            built = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], app, offline)
            require(built.returncode == 0, (tool, built.stdout, built.stderr))
            executed = subprocess.run([str(output)], cwd=app, env=offline, capture_output=True, timeout=30)
            require(executed.returncode == 0, (tool, executed.returncode, executed.stderr))
        vendored_header = app / "vendor/db/config.h"
        require(vendored_header.is_file(), vendored_header)
        vendored_header.write_text("#define PKG_VALUE 10\n")
        for tool in qq, qqc:
            output = app / f"drift-{Path(tool).name}"
            failed = invoke(tool, ["build", "-t", "native", "-o", str(output), "src/main.qq"], app, offline)
            require(failed.returncode == 1 and any(
                reason in failed.stderr for reason in ("vendor_drift:db", "sha_mismatch")
            ), failed.stderr)
            require(not output.exists(), output)


def interp_target(qq, qqc):
    with link_directory("qq-bundle-interp-") as harness:
        root = harness / "package"
        root.mkdir()
        env = settings(harness)
        (root / "qq.toml").write_text('name="probe"\n[link]\nc_sources=["bridge.c"]\n')
        (root / "bridge.c").write_text("int bridge_value(void) { return 5; }\n")
        (root / "main.qq").write_text(
            'import std/os\n'
            'extern "bridge_value" bridge_value() i32\n'
            'main() i32 uses io mem:\n'
            ' if os.argc()<2: return 0\n'
            ' if os.argv(1)=="trap": assert(false)\n'
            ' bridge_value()-5\n'
        )
        for tool in qq, seed_copy(harness, qqc, forward_to=qq):
            run = ["run", "-t", "interp", "main.qq"]
            idle = invoke(tool, run, root, env)
            require(idle.returncode == 0, (tool, idle))
            ordinary = invoke(tool, [*run, "--", "trap"], root, env)
            require(ordinary.returncode == 1 and "trap" in ordinary.stderr and "-t native" not in ordinary.stderr,
                    ordinary)
            reached = invoke(tool, [*run, "--", "foreign"], root, env)
            require(reached.returncode == 2 and "native" in reached.stderr, (tool, reached))
            native = invoke(tool, ["run", "-t", "native", "main.qq", "--", "foreign"], root, env)
            require(native.returncode == 0, (tool, native))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    choices = ("all", "staticlib", "temps", "env", "paths", "dev", "registry", "interp")
    parser.add_argument("--case", choices=choices, default="all")
    args = parser.parse_args()
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    if args.case == "all":
        check(qq, qqc)
        print("PASS bundled C source staging, native linkage, and input checks")
    elif args.case == "staticlib":
        staticlib_bundle(qq, qqc)
        print("PASS bundled C sources link into static and shared libraries with qq and qqc")
    elif args.case == "temps":
        save_temps_scope(qq, qqc)
        print("PASS qq and qqc keep bundle sources outside package-root TMPDIR")
    elif args.case == "env":
        env_bundle_rejection(qq, qqc)
        print("PASS nested .ENV is rejected by qq and qqc before C compilation")
    elif args.case == "dev":
        dev_bundle_verify(qq)
        print("PASS pkg-verify checks dev-only bundle inputs without compiling C")
    elif args.case == "paths":
        invalid_bundle_path_rejection(qq, qqc)
        print("PASS malformed include paths and a dot C source are rejected by qq and qqc")
    elif args.case == "interp":
        interp_target(qq, qqc)
        print("PASS both interpreters suggest native when they reach a bundled C call")
    elif args.case == "registry":
        registry_bundle(qq, qqc)
        print("PASS registry bundle pinning and offline vendor replay")


def check(qq, qqc):
    staticlib_bundle(qq, qqc)
    save_temps_scope(qq, qqc)
    from test_pkg_bundle_mingw import check as check_mingw
    check_mingw(qq, qqc)
    env_bundle_rejection(qq, qqc)
    dev_bundle_verify(qq)
    invalid_bundle_path_rejection(qq, qqc)
    registry_bundle(qq, qqc)
    interp_target(qq, qqc)


if __name__ == "__main__":
    main()
