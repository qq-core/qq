#!/usr/bin/env python3
"""Link mutually dependent static archives through both package link plans."""

import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LEFT = "qq_archive_left"
RIGHT = "qq_archive_right"
MODULE = "qq-archive-fixture"


def run(args, cwd, config, expected=0):
    result = subprocess.run(args, cwd=cwd, env=config, text=True, capture_output=True, timeout=60)
    if result.returncode != expected:
        raise AssertionError((args, result.returncode, result.stdout, result.stderr))
    return result


def archives(directory, cc, ar, config):
    # The entry and leaf must be in separate objects so the linker pulls them
    # from the left archive at different points in the link.
    units = {
        "entry": "int archive_middle(void); int archive_entry(void) { return archive_middle(); }",
        "middle": "int archive_leaf(void); int archive_middle(void) { return archive_leaf(); }",
        "leaf": "int archive_leaf(void) { return 42; }",
    }
    for name, source in units.items():
        (directory / f"{name}.c").write_text(source + "\n")
        run([cc, "-c", f"{name}.c", "-o", f"{name}.o"], directory, config)
    run([ar, "rcs", f"lib{LEFT}.a", "entry.o", "leaf.o"], directory, config)
    run([ar, "rcs", f"lib{RIGHT}.a", "middle.o"], directory, config)


def check(qq: Path, qqc: Path) -> None:
    cc, ar, clang = (shutil.which(tool) for tool in ("cc", "ar", "clang"))
    if os.name != "posix" or not (cc and ar and clang):
        print("SKIP package static link order requires POSIX cc, ar and clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq-static-link-order-") as tmp:
        root = Path(tmp).resolve()
        app = root / "app"
        library = app / "native libs"
        library.mkdir(parents=True)
        fake_bin = root / "tools"
        fake_bin.mkdir()
        queries, link = root / "pkg-config.log", root / "clang.log"
        config = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                      QQ_STD=str(ROOT / "std"), PATH=str(fake_bin) + os.pathsep + os.environ.get("PATH", os.defpath),
                      QQ_TEST_CONFIG_LOG=str(queries), QQ_TEST_CLANG_LOG=str(link), QQ_TEST_REAL_CLANG=clang)
        archives(library, cc, ar, config)
        fake = fake_bin / "pkg-config"
        flags = f"-L'native libs' -l{LEFT}"
        fake.write_text(
            f'#!/bin/sh\n[ "$*" = "--libs {MODULE}" ] || exit 1\n'
            'printf "%s\\n" "$*" >> "$QQ_TEST_CONFIG_LOG"\n'
            f'printf "%s\\n" {shlex.quote(flags)}\n'
        )
        fake.chmod(0o755)
        driver = fake_bin / "clang"
        driver.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@" >> "$QQ_TEST_CLANG_LOG"\n'
            'exec "$QQ_TEST_REAL_CLANG" "$@"\n'
        )
        driver.chmod(0o755)
        (app / "main.qq").write_text(
            'extern "archive_entry" entry() i32 uses io\nmain() i32 uses io mem: entry()\n'
        )
        manifest = app / "qq.toml"
        base = 'name="app"\nversion="1.0.0"\n'

        def build(phase, paths, expected_queries):
            for compiler, stage in ((qq, "selfhost"), (qqc, "stage0")):
                queries.write_text("")
                link.write_text("")
                out = root / f"{phase}-{stage}"
                run([compiler, "build", "-t", "native", "main.qq", "-o", out], app, config)
                args = link.read_text().splitlines()
                query_log = queries.read_text().splitlines()
                if query_log != expected_queries:
                    raise AssertionError((phase, stage, query_log))
                search = [(app / arg[2:]).resolve() for arg in args if arg.startswith("-L")]
                if search != paths:
                    raise AssertionError((phase, stage, search))
                libraries = [arg for arg in args if arg in (f"-l{LEFT}", f"-l{RIGHT}")]
                if libraries != [f"-l{LEFT}", f"-l{RIGHT}", f"-l{LEFT}"]:
                    raise AssertionError((phase, stage, args))
                result = run([out], app, config, expected=42)
                if result.stdout or result.stderr:
                    raise AssertionError(result)

        manifest.write_text(
            base + f'[link]\nsearch=["native libs"]\nlibs=["{LEFT}", "{RIGHT}", "{LEFT}"]\n'
        )
        build("repeated", [library], [])

        # Keep a direct edge to the provider. The transitive order still has
        # to place the bridge before it and replay the shared query at both ends.
        config_link = f'[link]\npkg_config=["{MODULE}"]\n'
        packages = {
            "aprovider": config_link,
            "mbridge": '[deps]\naprovider={path="../aprovider"}\n'
                       f'[link]\nsearch=["native libs"]\nlibs=["{RIGHT}"]\n',
            "zconsumer": '[deps]\nmbridge={path="../mbridge"}\n' + config_link,
        }
        for name, text in packages.items():
            package = root / name
            package.mkdir()
            (package / "lib.qq").write_text("value() int: 1\n")
            (package / "qq.toml").write_text(f'name="{name}"\nversion="1.0.0"\n' + text)
        for name in packages:
            (root / name / library.name).mkdir()
        for name, archive in (("aprovider", LEFT), ("mbridge", RIGHT)):
            native = root / name / library.name
            (library / f"lib{archive}.a").rename(native / f"lib{archive}.a")
        manifest.write_text(
            base + '[deps]\naprovider={path="../aprovider"}\nzconsumer={path="../zconsumer"}\n'
            '[allow-unsafe]\naprovider=["extern"]\nmbridge=["extern"]\nzconsumer=["extern"]\n'
        )
        run([qq, "sync", "--json"], app, config)
        paths = [root / name / library.name for name in ("zconsumer", "mbridge", "aprovider")]
        build("transitive", paths, [f"--libs {MODULE}"])
    print("PASS package native static archive order on Selfhost and Stage 0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    check(args.qq.resolve(), args.qqc.resolve())
