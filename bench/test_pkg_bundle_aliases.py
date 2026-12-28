#!/usr/bin/env python3
"""Check which C snapshots and native objects package aliases can share."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def fixture_parent():
    # Both compilers skip temporary paths containing '=' when mapping C source paths.
    if os.name == "posix":
        for base in (tempfile.gettempdir(), os.getenv("TMP"), os.getenv("TEMP"), "/tmp", "/var/tmp"):
            if not base or not Path(base).is_dir():
                continue
            if "=" not in str(Path(base).resolve()) and os.access(base, os.W_OK | os.X_OK):
                return base
        raise RuntimeError("no usable temporary directory for the C staging check")
    return None


def trace_staging(root, config):
    # Count copies when Clang sees the source, before the compiler removes its temporary trees.
    tools, temp, log = root / "tools", root / "temp", root / "staged"
    tools.mkdir()
    temp.mkdir()
    clang = shutil.which("clang")
    if not clang:
        raise AssertionError("native builds require clang")
    wrapper = tools / "clang"
    wrapper.write_text(
        '#!/bin/sh\n'
        'for arg do\n'
        '  if [ "$arg" != "${arg%/bridge.c}" ]\n  then\n'
        '    find "$QQ_TEST_TEMP" -type f -name bridge.c -print >> "$QQ_TEST_LOG" || exit 1\n'
        '    break\n'
        '  fi\n'
        'done\n'
        'exec "$QQ_TEST_CLANG" "$@"\n'
    )
    wrapper.chmod(0o755)
    config.update(PATH=f"{tools}{os.pathsep}{config.get('PATH', os.defpath)}", TMPDIR=str(temp),
                  QQ_TEST_TEMP=str(temp), QQ_TEST_LOG=str(log), QQ_TEST_CLANG=os.path.abspath(clang))
    return log


def exercise(root, qq, compiler, stage, case):
    app, bridge = root / "app", root / "bridge"
    (app / "src").mkdir(parents=True)
    (bridge / "src").mkdir(parents=True)
    (bridge / "src/lib.qq").write_text("value() i32: 1\n")
    (bridge / "qq.toml").write_text('name="bridge"\nversion="1.0.0"\n[link]\nc_sources=["bridge.c"]\n')
    (bridge / "marker.h").write_text("#define LAYOUT_VALUE 29\n")
    c_source = bridge / "bridge.c"
    c_text = (
        '#if __has_include("branch/../marker.h")\n#include "branch/../marker.h"\n'
        'int qq_layout_constant(void) { return LAYOUT_VALUE; }\n#else\n'
        'int qq_alias_constant(void) { return 17; }\n#endif\n'
    )
    c_source.write_text(c_text)
    app_base = 'name="app"\n'
    first = '[deps]\nfirst={path="../bridge"}\n'
    second = 'second={path=".././bridge/."}\n'
    first_grant = '[allow-unsafe]\nfirst=["extern"]\n'
    grants = first_grant + 'second=["extern"]\n'
    manifest = app / "qq.toml"
    manifest.write_text(app_base + first + second + grants)
    source = app / "src/main.qq"
    cache = root / "cache"
    config = dict(os.environ, TMPDIR=str(root), QQ_HOME=str(root / "home"), QQ_CACHE=str(cache),
                  QQ_CACHE_DIR=str(root / "checks"), QQ_STD=str(ROOT / "std"))

    def run(args, error=None):
        result = subprocess.run(args, cwd=app, env=config, capture_output=True, text=True, timeout=60)
        if error is None and result.returncode != 0:
            raise AssertionError((stage, args, result.stdout, result.stderr))
        if error is not None and (result.returncode == 0 or error not in result.stderr):
            raise AssertionError((stage, args, error, result))
        return result

    def package(command):
        result = json.loads(run([qq, command, "--json"]).stdout)
        if not result["ok"] or result["n"] != 2:
            raise AssertionError((stage, command, result))

    def build(name, *, extra="", answer=17, error=None):
        declarations = 'extern "qq_alias_constant" alias_value() i32\n'
        expression = "alias_value()+first.value()+second.value()"
        if extra:
            declarations += f'extern "qq_{extra}_constant" extra_value() i32\n'
            expression += "+extra_value()"
        source.write_text(
            "import first\nimport second\n" + declarations
            + f"main() i32 uses mem: if {expression}=={answer + 2}: 0 else: 1\n"
        )
        output = root / (name + (".exe" if os.name == "nt" else ""))
        run([compiler, "build", "-t", "native", "src/main.qq", "-o", output], error)
        if error is None:
            run([output])
        if pinfile.read_bytes() != lock:
            raise AssertionError((stage, name, "build changed qq.lock"))

    package("sync")
    pinfile = app / "qq.lock"
    lock = pinfile.read_bytes()
    if case in ("all", "live"):
        original = config.copy()
        log = trace_staging(root, config) if os.name == "posix" else None
        manifest.write_text(app_base + first + second + first_grant)
        build("live-missing-grant", error="link_requires_extern:second")
        manifest.write_text(app_base + first + second + grants)
        build("live")
        config = original
        if log is not None:
            copies = sorted(set(log.read_text().splitlines())) if log.exists() else []
            if len(copies) != 1:
                raise AssertionError((stage, "expected one staged bridge.c", copies))
        print(f"PASS {stage} shares C objects across live aliases", flush=True)
        if case == "live":
            return

    package("vendor")
    if case in ("all", "mixed"):
        manifest.write_text(app_base + first + grants)
        c_source.write_text("int qq_live_constant(void) { return 23; }\n")
        build("mixed", extra="live", answer=40)
        c_source.write_text(c_text)
        print(f"PASS {stage} keeps a changed live origin separate from its pin", flush=True)

    manifest.write_text(app_base + grants)
    bridge.rename(root / "bridge-offline")
    if cache.exists():
        cache.rename(root / "cache-offline")
    second_copy = app / "vendor/second"
    if case in ("all", "vendor"):
        build("vendor")
        manifest.write_text(app_base + first_grant)
        build("missing-grant", error="link_requires_extern:second")
        manifest.write_text(app_base + grants)
        (second_copy / "bridge.c").write_text("int qq_alias_constant(void) { return 19; }\n")
        build("changed-copy", error="vendor_drift:second" if stage == "selfhost" else "sha_mismatch")
        (second_copy / "bridge.c").write_text(c_text)
        print(f"PASS {stage} shares offline objects after checking both grants and vendor copies", flush=True)

    if case in ("all", "layout"):
        (second_copy / "branch/leaf").mkdir(parents=True)
        build("layout", extra="layout", answer=46)
        print(f"PASS {stage} keeps different staged directory layouts separate", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--stage", choices=("both", "selfhost", "stage0"), default="both")
    parser.add_argument("--case", choices=("all", "live", "vendor", "mixed", "layout"), default="all")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-bundle-aliases-", dir=fixture_parent()) as directory:
        for stage, compiler in (("selfhost", args.qq), ("stage0", args.qqc)):
            if args.stage in ("both", stage):
                exercise(Path(directory).resolve() / stage, args.qq.resolve(), compiler.resolve(), stage, args.case)
