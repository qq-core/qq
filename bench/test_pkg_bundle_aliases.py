#!/usr/bin/env python3
"""Check which native objects package aliases can share."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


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
    grants = '[allow-unsafe]\nfirst=["extern"]\nsecond=["extern"]\n'
    manifest = app / "qq.toml"
    manifest.write_text(app_base + first + second + grants)
    source = app / "src/main.qq"
    cache = root / "cache"
    config = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(cache),
                  QQ_CACHE_DIR=str(root / "checks"), QQ_STD=str(ROOT / "std"))

    def run(args, error=None):
        result = subprocess.run(args, cwd=app, env=config, capture_output=True, text=True, timeout=60)
        if error is None:
            assert result.returncode == 0, (stage, args, result.stdout, result.stderr)
        else:
            assert result.returncode != 0 and error in result.stderr, (stage, args, result)
        return result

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

    assert json.loads(run([qq, "sync", "--json"]).stdout)["n"] == 2
    pinfile = app / "qq.lock"
    lock = pinfile.read_bytes()
    if case in ("all", "live"):
        build("live")
        print(f"PASS {stage} shares C objects across live aliases", flush=True)
        if case == "live":
            return

    assert json.loads(run([qq, "vendor", "--json"]).stdout)["n"] == 2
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
        manifest.write_text(app_base + grants.replace('second=["extern"]\n', ""))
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
    assert pinfile.read_bytes() == lock


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--stage", choices=("both", "selfhost", "stage0"), default="both")
    parser.add_argument("--case", choices=("all", "live", "vendor", "mixed", "layout"), default="all")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-bundle-aliases-") as directory:
        for stage, compiler in (("selfhost", args.qq), ("stage0", args.qqc)):
            if args.stage in ("both", stage):
                exercise(Path(directory).resolve() / stage, args.qq.resolve(), compiler.resolve(), stage, args.case)
