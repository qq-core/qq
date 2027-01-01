#!/usr/bin/env python3
"""Check host include queries for bundled C and preserve static package audits."""

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

from seed_fixture import seed_copy

ROOT = Path(__file__).resolve().parents[1]
MODULE = "qq-fixture-sdk"
HEADERS = f"--cflags-only-I {MODULE}"
LIBS = f"--libs {MODULE}"


def run(tool, args, cwd, env, *, error=""):
    result = subprocess.run([str(tool), *args], cwd=cwd, env=env,
                            text=True, capture_output=True, timeout=60)
    if result.returncode != int(bool(error)) or error not in result.stderr:
        raise AssertionError((result, error))
    return result


def check_json(tool, args, cwd, env, *, count=None):
    report = json.loads(run(tool, args, cwd, env).stdout)
    if report.get("ok") is not True or (count is not None and report.get("n") != count):
        raise AssertionError((tool, args, report))
    return report


def check_queries(trace, *expected):
    actual = trace.read_text().splitlines() if trace.exists() else None
    if actual != (list(expected) if expected else None):
        raise AssertionError(("pkg-config queries", expected, actual))
    if expected:
        trace.unlink()


def make_sdk(root, cc, ar):
    sdk = root / "custom SDK café"
    (sdk / "include").mkdir(parents=True)
    (sdk / "lib/pkgconfig").mkdir(parents=True)
    (sdk / "include/qq_fixture_sdk.h").write_text("int sdk_value(void);\n")
    src, obj = sdk / "value.c", sdk / "value.o"
    src.write_text("int sdk_value(void) { return 23; }\n")
    subprocess.run([cc, "-c", src, "-o", obj], check=True, timeout=30)
    lib = sdk / "lib/libqq_fixture_sdk.a"
    subprocess.run([ar, "rcs", lib, obj], check=True, timeout=30)
    (sdk / f"lib/pkgconfig/{MODULE}.pc").write_text(
        f"prefix={sdk}\nlibdir=${{prefix}}/lib\nincludedir=${{prefix}}/include\n"
        "Name: qq fixture SDK\nDescription: Custom prefix fixture\nVersion: 1.0.0\n"
        'Libs: -L"${libdir}" -lqq_fixture_sdk\nCflags: -I"${includedir}" -I. -I./headers//./local/\n',
        encoding="utf-8",
    )
    return sdk, lib


def make_bridge(root, name, offset, *, link_sdk):
    bridge = root / name
    (bridge / "src").mkdir(parents=True)
    (bridge / "headers/local").mkdir(parents=True)
    (bridge / "qq_fixture_root.h").write_text("#define BRIDGE_BASE 1\n")
    (bridge / "headers/local/qq_fixture_local.h").write_text(f"#define BRIDGE_OFFSET {offset - 1}\n")
    (bridge / "bridge.c").write_text(
        "#include <qq_fixture_sdk.h>\n#include <qq_fixture_root.h>\n#include <qq_fixture_local.h>\n"
        f"int {name}_value(void) {{ return sdk_value() + BRIDGE_BASE + BRIDGE_OFFSET; }}\n"
    )
    (bridge / "src/lib.qq").write_text(
        f'extern "{name}_value" bridge_value() i32 uses io\n'
        'value() i32 uses io mem: bridge_value()\n'
    )
    libs = f'pkg_config = ["{MODULE}"]\n' if link_sdk else ""
    (bridge / "qq.toml").write_text(
        f'name = "{name}"\nversion = "0.1.0"\n[link]\nc_sources = ["bridge.c"]\n'
        f'pkg_config_headers = ["{MODULE}"]\n' + libs
    )
    return bridge


def check_offline(qq, seed, root, env, trace):
    registry, app = root / "registry", root / "offline"
    (registry / "index").mkdir(parents=True)
    make_bridge(registry / "dist", "bridge", 19, link_sdk=True)
    (registry / "index/bridge.toml").write_text(
        '[[version]]\nnum = "0.1.0"\nsource = "dir:dist/bridge"\n'
    )
    (app / "src").mkdir(parents=True)
    (app / "src/main.qq").write_text("import bridge\nmain() int uses io mem: if bridge.value() == 42: 0 else: 1\n")
    (app / "qq.toml").write_text(
        '[deps]\nbridge = "0.1.0"\n[allow-unsafe]\nbridge = ["extern", "mem"]\n'
    )
    repo = dict(env, QQ_REGISTRY=registry.as_uri())
    for command in ("sync", "vendor"):
        check_json(qq, [command, "--json"], app, repo, count=1)
        check_queries(trace)
    original_lock = (app / "qq.lock").read_bytes()
    shutil.rmtree(registry)
    cold = dict(repo, QQ_CACHE=str(root / "cold-cache"))
    for tool in (qq, seed):
        check_json(tool, ["pkg-verify", "--json"], app, cold, count=1)
        check_queries(trace)
        run(tool, ["run", "-t", "native", "src/main.qq"], app, cold)
        check_queries(trace, HEADERS, LIBS)
    header = app / "vendor/bridge/headers/local/qq_fixture_local.h"
    header.write_text("#define BRIDGE_OFFSET 20\n")
    for tool, error in ((qq, "vendor_drift:bridge"), (seed, "sha_mismatch")):
        run(tool, ["run", "-t", "native", "src/main.qq"], app, cold, error=error)
        check_queries(trace)
        if (app / "qq.lock").read_bytes() != original_lock:
            raise AssertionError(f"{tool} changed the offline lock after a vendored header edit")
    print("PASS paired offline linking and locked vendored headers")


def check_link_preflight(qq, seed, app, manifest, env, trace):
    tools = app.parent / "link-tools"
    tools.mkdir()
    real_clang = shutil.which("clang", path=env["PATH"])
    if not real_clang:
        raise AssertionError("Clang is required to check native link preflight")
    compiled = tools / "clang-ran"
    clang = tools / "clang"
    clang.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> "$QQ_TEST_CLANG_LOG"\n'
        'exec "$QQ_TEST_REAL_CLANG" "$@"\n'
    )
    clang.chmod(0o755)
    settings = dict(env, QQ_TEST_REAL_CLANG=real_clang, QQ_TEST_CLANG_LOG=str(compiled),
                    PATH=f"{tools}{os.pathsep}{env['PATH']}")
    original = manifest.read_text()
    args = ["run", "-t", "native", "src/main.qq"]
    for tool in (qq, seed):
        run(tool, args, app, settings)
        clang_args = compiled.read_text().splitlines() if compiled.exists() else []
        if not any(arg.endswith("/bridge.c") for arg in clang_args):
            raise AssertionError((tool, "missing bridge.c", clang_args))
        compiled.unlink()
        check_queries(trace, HEADERS, LIBS)
        manifest.write_text(original + 'pkg_config = ["qq-fixture-missing-sdk"]\n')
        try:
            run(tool, args, app, settings, error="link_pkg_config_failed:qq-fixture-missing-sdk")
            if compiled.exists():
                raise AssertionError((tool, "ran Clang before link preflight", compiled.read_text()))
            check_queries(trace, HEADERS, LIBS, "--libs qq-fixture-missing-sdk")
        finally:
            manifest.write_text(original)
    print("PASS missing SDK reported before either compiler runs Clang")


def check(qq, qqc, pkg_config, cc, ar, root):
    sdk, lib = make_sdk(root, cc, ar)
    quoted = shutil.copytree(sdk, root / r"SDK files\current")
    first = make_bridge(root, "first", 19, link_sdk=True)
    second = make_bridge(root, "second", 4, link_sdk=False)
    app = root / "app"
    (app / "src").mkdir(parents=True)
    (app / "src/main.qq").write_text(
        "import first\nimport second\nmain() int uses io mem:\n"
        " if first.value() != 42 || second.value() != 27: return 1\n 0\n"
    )
    (app / "qq.toml").write_text(
        'name = "client"\nversion = "0.1.0"\n[deps]\n'
        'first = { path = "../first" }\nsecond = { path = "../second" }\n'
        '[allow-unsafe]\nfirst = ["extern", "mem"]\nsecond = ["extern", "mem"]\n'
    )
    tools = root / "tools"
    tools.mkdir()
    trace = root / "queries"
    wrapper = tools / "pkg-config"
    wrapper.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$QQ_TEST_QUERY_LOG"\n'
        'if [ "$1" = "--cflags-only-I" ] && [ -n "$QQ_TEST_INCLUDE_OUTPUT" ]; then\n'
        '  printf "%s\\n" "$QQ_TEST_INCLUDE_OUTPUT"\n  exit 0\nfi\n'
        'if [ "$1" = "--libs" ] && [ -n "$QQ_TEST_LIB_OUTPUT" ]; then\n'
        '  printf "%s\\n" "$QQ_TEST_LIB_OUTPUT"\n  exit 0\nfi\n'
        'exec "$QQ_TEST_PKG_CONFIG" "$@"\n'
    )
    wrapper.chmod(0o755)
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(root / "home"),
               QQ_CACHE=str(root / "cache"), PKG_CONFIG_LIBDIR=str(sdk / "lib/pkgconfig"),
               PKG_CONFIG_PATH="", PKG_CONFIG_SYSROOT_DIR="", QQ_TEST_QUERY_LOG=str(trace),
               QQ_TEST_INCLUDE_OUTPUT="", QQ_TEST_LIB_OUTPUT="",
               QQ_TEST_PKG_CONFIG=pkg_config, PATH=f"{tools}{os.pathsep}{os.environ.get('PATH', '')}")
    seed = seed_copy(root / "stage0", qqc, forward_to=qq)
    no_bundle = root / "no-bundle"
    no_bundle.mkdir()
    (no_bundle / "main.qq").write_text("main() int: 0\n")
    (no_bundle / "qq.toml").write_text(f'[link]\npkg_config_headers = ["{MODULE}"]\n')
    for index, tool in enumerate((qq, seed)):
        run(tool, ["run", "-t", "native", "main.qq"], no_bundle, env,
            error="link_headers_require_c_sources")
        check_queries(trace)
        for cmd in (["sync", "--json"], ["pkg-verify", "--json"]):
            check_json(tool, cmd, app, env, count=2)
            check_queries(trace)
        report = check_json(tool, ["safety", "--json", "src/main.qq"], app, env)
        headers = sorted((row["package"], row["pkg_config_headers"]) for row in report["native_link"])
        if headers != [("first", [MODULE]), ("second", [MODULE])]:
            raise AssertionError((tool, report["native_link"]))
        check_queries(trace)
        dll_source = root / f"only-{index}.c"
        run(tool, ["build", "-t", "dll", "--emit-header", "--emit-def", "-o", str(dll_source), "src/lib.qq"],
            first, env)
        for ext in (".c", ".h", ".def"):
            output = dll_source.with_suffix(ext)
            if not output.is_file() or not output.stat().st_size:
                raise AssertionError((tool, "missing or empty output", output))
        check_queries(trace)
        run(tool, ["run", "-t", "native", "src/main.qq"], app, env)
        check_queries(trace, HEADERS, LIBS)
        split = dict(env, QQ_TEST_INCLUDE_OUTPUT=f'-I {shlex.quote(str(sdk / "include"))} -I .//./ -I ./headers/local/',
                     QQ_TEST_LIB_OUTPUT=f'-L {shlex.quote(str(sdk / "lib"))} -l qq_fixture_sdk')
        run(tool, ["run", "-t", "native", "src/main.qq"], app, split)
        check_queries(trace, HEADERS, LIBS)
        # Use a literal backslash in a POSIX directory name to exercise both path parsers.
        paths = dict(env, QQ_TEST_INCLUDE_OUTPUT=f'-I"{quoted}/include" -I. -I./headers/local',
                     QQ_TEST_LIB_OUTPUT=f'-L"{quoted}/lib" -lqq_fixture_sdk')
        run(tool, ["run", "-t", "native", "src/main.qq"], app, paths)
        check_queries(trace, HEADERS, LIBS)
        archive = root / f"lib-{index}.a"
        run(tool, ["build", "-t", "staticlib", "--emit-header", "-o", str(archive), "src/lib.qq"], first, env)
        check_queries(trace, HEADERS)
        consumer, out = root / "consumer.c", root / "consumer"
        consumer.write_text(f'#include "{archive.with_suffix(".h").name}"\n'
                            'int main(void) { return value() == 42 ? 0 : 1; }\n')
        subprocess.run([cc, consumer, archive, lib, "-lm", "-o", out], check=True, timeout=30)
        subprocess.run([out], check=True, timeout=30)
        for flags, error in (("-DLOCAL_FLAG", "link_pkg_config_unsupported:-DLOCAL_FLAG"),
                             ("-I ../headers", "link_pkg_config_bad_dir"),
                             ("-I ./../headers", "link_pkg_config_bad_dir"),
                             ("-I ./headers//./../headers", "link_pkg_config_bad_dir"),
                             ("-I ./headers//target/.", "link_pkg_config_bad_dir"),
                             ("-I", "link_pkg_config_unsupported:-I")):
            run(tool, ["run", "-t", "native", "src/main.qq"], app,
                dict(env, QQ_TEST_INCLUDE_OUTPUT=flags), error=error)
            check_queries(trace, HEADERS)
        for flags, error in (("-L", "link_pkg_config_unsupported:-L"),
                             ("-l ''", "link_pkg_config_bad_lib")):
            run(tool, ["run", "-t", "native", "src/main.qq"], app,
                dict(env, QQ_TEST_LIB_OUTPUT=flags), error=error)
            check_queries(trace, HEADERS, LIBS)
        print(f"PASS {tool.name} custom SDK, per-package headers, static archive and audit")
    check_link_preflight(qq, seed, app, second / "qq.toml", env, trace)
    check_offline(qq, seed, root, env, trace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--require-tools", action="store_true",
                        help="Fail if required host tools are unavailable")
    args = parser.parse_args()
    pkg_config = shutil.which("pkg-config") or shutil.which("pkgconf")
    cc, ar = shutil.which("cc") or shutil.which("clang"), shutil.which("ar")
    if os.name != "posix" or not (pkg_config and cc and ar):
        if args.require_tools:
            parser.error("requires POSIX, pkg-config, a C compiler and ar")
        print("SKIP requires POSIX, pkg-config, a C compiler and ar")
        return
    with tempfile.TemporaryDirectory(prefix="qq-pkg-config-headers-") as tmp:
        check(args.qq.resolve(), args.qqc.resolve(), pkg_config, cc, ar, Path(tmp).resolve())


if __name__ == "__main__":
    main()
