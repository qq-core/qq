#!/usr/bin/env python3
"""Exercise a public C export with the same name as the executable initializer."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
mut counter i32 = _seed()

_seed() i32: 41

qq_init() i32 uses state:
 counter++
 counter
"""
SHARED_PROBE = """\
import ctypes
import sys

initialize = ctypes.CDLL(sys.argv[1]).qq_init
initialize.restype = ctypes.c_int32
values = initialize(), initialize()
if values != (42, 43):
    raise SystemExit(f"{sys.argv[1]} returned {values} after initialization")
"""


def run(args, root, settings):
    result = subprocess.run(args, cwd=root, env=settings, text=True, capture_output=True, timeout=60)
    if result.returncode != 0:
        command = subprocess.list2cmdline(map(os.fspath, args))
        raise SystemExit(f"{command} exited {result.returncode}\n{result.stdout}{result.stderr}")


def consumer(root, settings, cc, header, *objects):
    source = root / "consumer.c"
    binary = root / f"consumer-{cc}.exe"
    source.write_text(
        f'#include "{header}"\n'
        'int main(void) { return qq_init() != 42 || qq_init() != 43; }\n',
        encoding="utf-8",
    )
    run([cc, "-std=c11", "-DQQ_STATIC", source, *objects, "-o", binary], root, settings)
    run([binary], root, settings)
    binary.unlink()


def check(root, compiler, ccs):
    root.mkdir()
    settings = dict(os.environ, LC_ALL="C", QQ_STD=str(ROOT / "std"), QQ_HOME=str(root / "home"),
                    QQ_CACHE=str(root / "cache"), QQ_CACHE_DIR=str(root / "checks"))
    (root / "api.qq").write_text(SOURCE, encoding="utf-8")
    build = [compiler, "build", "--emit-header"]
    run([*build, "-t", "staticlib", "-o", "libapi.a", "api.qq"], root, settings)
    for cc in ccs:
        consumer(root, settings, cc, "libapi.h", "libapi.a")

    target = "dll" if os.name == "nt" else "dylib" if sys.platform == "darwin" else "so"
    library = root / f"libapi.{target}"
    run([*build, "-t", target, "-o", library, "api.qq"], root, settings)
    run([sys.executable, "-c", SHARED_PROBE, library], root, settings)

    run([*build, "-t", "dll", "--emit-def", "-o", "api.c", "api.qq"], root, settings)
    exports = (root / "api.def").read_text(encoding="utf-8").split()
    if exports != ["LIBRARY", "api.dll", "EXPORTS", "qq_init"]:
        raise SystemExit(f"Unexpected DLL exports in {root / 'api.def'}: {exports}")
    for cc in ccs:
        consumer(root, settings, cc, "api.h", "api.c")
    print(f"PASS {compiler} library initializer with {', '.join(ccs)} consumers")


def main():
    exe = ".exe" if os.name == "nt" else ""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / f"qq{exe}")
    parser.add_argument("--seed", type=Path)
    args = parser.parse_args()
    ccs = [cc for cc in ("gcc", "clang") if shutil.which(cc)]
    if "clang" not in ccs:
        parser.error("Clang is required to build the native library")
    with tempfile.TemporaryDirectory(prefix="qq-library-init-") as temp:
        root = Path(temp).resolve()
        check(root / "selfhost", args.qq.resolve(strict=True), ccs)
        if args.seed is not None:
            check(root / "stage0", args.seed.resolve(strict=True), ccs)


if __name__ == "__main__":
    main()
