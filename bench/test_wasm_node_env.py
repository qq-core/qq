#!/usr/bin/env python3
"""Check Node environment reads across memory growth in verified Wasm."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner
from verify_receipts import build_probe
from verify_wasm_node import build_launcher, node_command, verify_image


ROOT = Path(__file__).resolve().parents[1]
SOURCE = """import std/os
import std/str

main() uses alloc io mem:
 first=os.env("QQ_TEST_WASM_ENV_FIRST") ?? ""
 assert(first=="AΩ🦊")
 use room=str.buf_with_cap(4*1024*1024)
 room.push_byte(42)
 assert(room.as_str()=="*")
 assert((os.env("QQ_TEST_WASM_ENV_FIRST") ?? "")==first)
 assert((os.env("QQ_TEST_WASM_ENV_SECOND") ?? "")=="Second Ω")
 assert((os.env("QQ_TEST_WASM_ENV_EMPTY") ?? "missing")=="")
 assert(os.env("QQ_TEST_WASM_ENV_MISSING")==none)
 puts("ok")
"""


def fixture_settings(**extra):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_TEST_WASM_ENV_FIRST="AΩ🦊",
                    QQ_TEST_WASM_ENV_SECOND="Second Ω", QQ_TEST_WASM_ENV_EMPTY="", **extra)
    for key in ("QQ_TEST_WASM_ENV_MISSING", "QQ_WEB_TRACE", "QQ_WEB_EVENTS"):
        settings.pop(key, None)
    return settings


def check_output(command, cwd, settings, label):
    result = subprocess.run(command, cwd=cwd, env=settings, capture_output=True, timeout=60)
    actual = result.returncode, result.stdout, result.stderr
    if actual != (0, b"ok\n", b""):
        raise ValueError(f"{label} produced {actual!r}")
    print(f"PASS {label}", flush=True)


def check_environment(qq, fixture, text, settings):
    with tempfile.TemporaryDirectory(prefix="qq-wasm-env-") as directory:
        work = Path(directory).resolve()
        source = work / f"{fixture}.qq"
        source.write_text(text, encoding="utf-8")
        direct = direct_runner("x86_64-linux", ROOT) == ()
        probe = build_probe(qq, ROOT, work, settings, direct=direct)
        launcher = build_launcher(qq, work, settings)
        for release in (False, True):
            profile = "release" if release else "dev"
            root = work / profile
            root.mkdir()
            checked = verify_image(qq, probe, source, root, settings, release)
            command = node_command(launcher, checked, root, settings)
            check_output(command, root, settings, f"{fixture} verified wasm32 {profile}")
        for target in ("wasm32", "web"):
            command = [qq, "run", "-t", target, "--release", "--strict-borrows", source]
            check_output(command, ROOT, settings, f"{fixture} CLI {target} release")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    check_environment(args.qq.resolve(), "env_growth", SOURCE, fixture_settings())


if __name__ == "__main__":
    main()
