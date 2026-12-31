#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check configured SDK path selection in native checks and the named catalogue."""

import argparse
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile

if __package__:
    from .query_client import stdio_process
    from .safety_matrix import Case, run_case
else:
    from query_client import stdio_process
    from safety_matrix import Case, run_case


def compiler_settings(sdk):
    settings = dict(os.environ, QQ_NO_CACHE="1")
    if sdk is None:
        settings.pop("QQ_STD", None)
    else:
        settings["QQ_STD"] = sdk
    return settings


def check(compiler: Path, work: Path, chosen: Path, installed: Path) -> list[str]:
    failures = []
    checked = 0

    def expect(sdk, args, status, match, *, cached=False):
        nonlocal checked
        checked += 1
        settings = compiler_settings(sdk)
        if cached:
            settings.update(QQ_NO_CACHE="0", QQ_CACHE_DIR=str(work / "cache" / compiler.name))
        p = subprocess.run(
            [compiler, *args], cwd=work, env=settings,
            capture_output=True, text=True, timeout=30,
        )

        if p.returncode != status or not match(p):
            failures.append(f"{compiler.name} QQ_STD={sdk!r} {' '.join(args)}: {p!r}")

    cases = (
        ("jump/../release/sdk", "physical_sdk", "lexical_sdk"),
        ("./chosen/../chosen/.", "chosen_sdk", "default_sdk"),
        ("selected-link", "chosen_sdk", "default_sdk"),
        ("./selected-link/.", "chosen_sdk", "default_sdk"),
        ("missing/../chosen", "default_sdk", "chosen_sdk"),
    )
    for sdk, hit, miss in cases:
        for mod, found in ((hit, True), (miss, False)):
            query = f"std/{mod}"
            (work / "probe.qq").write_text(
                f"import {query}\nlocal_value() uint: {mod}.sdk_value()\n", encoding="utf-8",
            )
            expect(sdk, ("check", "--json", "probe.qq"), int(not found),
                   lambda p: not p.stderr and json.loads(p.stdout)["ok"] is found)

            def named(p):
                data = json.loads(p.stdout)
                if not found:
                    return not p.stderr and data.get("ok") is False and data.get("query") == query
                return not p.stderr and [m["name"] for m in data["modules"]] == [mod]

            expect(sdk, ("std", "--json", query), int(not found), named)

    marker = chosen / "_sdk.qq"
    marker.write_text('const _SDK_VERSION = "99.2.0"\n', encoding="utf-8")
    try:
        for sdk, normalized in (("./chosen/../chosen/.", "chosen"),
                                ("./selected-link/.", str(chosen))):
            spelling = sdk if compiler.name == "qqc" else normalized
            expect(sdk, ("check", "--json", "probe.qq"), 1,
                   lambda p: f"incompatible stdlib in '{spelling}'" in p.stdout + p.stderr)
    finally:
        marker.unlink()

    manifest = work / "qq.toml"
    source = work / "probe.qq"
    command = ("check", "--json", source.name)
    skip = "--no-installed-sdk"
    program = "import std/default_sdk\nmain() int: if default_sdk.sdk_value()==6: 0 else: 1\n"
    source.write_text(program, encoding="utf-8")

    def clean(p):
        return not p.stderr and json.loads(p.stdout)["ok"] is True

    def missing(p):
        return "E108" in p.stdout + p.stderr and "std/default_sdk" in p.stdout + p.stderr

    # A clean check in the same cache must not mask the loss of an installed module.
    expect(None, command, 0, clean, cached=True)
    expect(None, (*command, skip), 1, missing, cached=True)
    expect(None, ("check", "--json", "std/default_sdk"), 0, clean)
    expect(None, ("check", skip, "--json", "std/default_sdk"), 1,
           lambda p: "E001" in p.stdout and "std/default_sdk" in p.stdout)
    expect(str(installed), ("check", skip, "--json", "std/default_sdk"), 0, clean)
    for args in (("run", "-t", "interp"), ("build", "-t", "c11", "-o", "probe.c")):
        expect(None, (*args, skip, source.name), 1, missing)
        expect(str(installed), (*args, skip, source.name), 0, lambda p: not p.stderr)

    # A sibling std/ can resolve as a relative import. Select a separate SDK in the manifest.
    local = program.replace("default_sdk", "chosen_sdk")
    case = Case("local_sdk", "cap", "run", "pass", local, clear_qq_std=True,
                profiles=(("interp", ("-t", "interp")), ("native", ("-t", "native"))),
                src_rel="src/main.qq",
                extra_files=(("qq.toml", 'name = "probe"\nstd = "fixture"\n'),
                             ("fixture/chosen_sdk.qq", "sdk_value() uint: 6\n")))
    result = run_case(str(compiler), compiler.name, case, str(work), compiler_settings(str(installed)), False)
    checked += 1
    if not result.ok:
        failures.append(f"{compiler.name} runtime SDK selection: {result.summary} {result.detail}")

    manifest.write_text('std = "chosen"\n', encoding="utf-8")
    try:
        source.write_text(local, encoding="utf-8")
        expect(None, (*command, skip), 0, clean)
        source.write_text('render(n uint) Buf uses alloc: f"{n:d}"\n', encoding="utf-8")
        for sdk in (None, "missing-sdk"):
            expect(sdk, command, 1, lambda p: "E108" in p.stdout and "buf_with_cap" in p.stdout)
        expect(str(installed), command, 0, lambda p: json.loads(p.stdout)["ok"])
        expect(None, ("std", "--json", "std/chosen_sdk"), 0,
               lambda p: [m["name"] for m in json.loads(p.stdout)["modules"]] == ["chosen_sdk"])
        source.write_text("import std/vec\nfirst(v vec.Vec<uint>) uint uses alloc: v[0]\n", encoding="utf-8")
        expect(None, command, 1, lambda p: "E116" in p.stdout)
        expect(None, (*command, skip), 1, lambda p: "E116" in p.stdout)
        expect(str(installed), command, 0, lambda p: json.loads(p.stdout)["ok"])
        marker.write_text('const _SDK_VERSION = "99.2.0"\n', encoding="utf-8")
        try:
            for args in (command, (*command, skip)):
                expect(None, args, 1, lambda p: "incompatible stdlib" in p.stdout + p.stderr)
        finally:
            marker.unlink()
        manifest.write_text('std = "missing-sdk"\n', encoding="utf-8")
        expect(None, command, 0, lambda p: json.loads(p.stdout)["ok"])
        local_sdk = work / "std"
        local_sdk.mkdir()
        try:
            shutil.copy2(chosen / "chosen_sdk.qq", local_sdk)
            source.write_text(local, encoding="utf-8")
            expect("missing-sdk", (*command, skip), 0, clean)
            manifest.write_text('name = "probe"\n', encoding="utf-8")
            expect(None, ("std", "--json", "std/default_sdk"), 0,
                   lambda p: [m["name"] for m in json.loads(p.stdout)["modules"]] == ["default_sdk"])
        finally:
            shutil.rmtree(local_sdk)
    finally:
        manifest.unlink()

    print(f"{compiler.name} configured SDK paths: {checked - len(failures)}/{checked} passed")
    return failures


def check_watch(compiler, work):
    source = work / "probe.qq"
    source.write_text("import std/default_sdk\nvalue() uint: default_sdk.sdk_value()\n", encoding="utf-8")
    manifest = work / "qq.toml"
    (work / "src").mkdir()
    # Only the nested SDK changes after the watcher captures the project directories.
    sdk_parent = work / "later"
    sdk_parent.mkdir()
    later = sdk_parent / "sdk"
    argv = [compiler, "serve", source.name]
    settings = compiler_settings(None)
    failures = []

    with stdio_process(argv, cwd=work, env=settings) as proc:
        def expect(label, ok):
            proc.stdin.write(b"c\n")
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 15)[0]:
                raise RuntimeError(f"SDK watch timed out after {label}")
            reply = json.loads(proc.stdout.readline())
            cold = subprocess.run(argv, cwd=work, env=settings, input=b"c\n",
                                  capture_output=True, check=True, timeout=15)
            if cold.stderr or reply != json.loads(cold.stdout) or reply["ok"] != ok:
                failures.append(f"SDK watch after {label}: {reply!r}, fresh={cold.stdout!r}")

        expect("startup", True)
        manifest.write_text('std = "chosen"\n', encoding="utf-8")
        expect("manifest creation", False)
        manifest.write_text('std = "later/sdk"\n', encoding="utf-8")
        expect("missing SDK selection", True)
        later.mkdir()
        expect("SDK directory creation", False)
        later.rmdir()
        expect("SDK directory removal", True)
        manifest.unlink()
        expect("manifest removal", True)
    print(f"qq configured SDK watch: {6 - len(failures)}/6 passed")
    return failures


def check_nested_install(install, work):
    # An installed compiler can live inside a checkout with its own bin/qq and std.
    outer = install.parent
    (outer / "bin").mkdir()
    (outer / "std").mkdir()
    qq = install / "bin/qq"
    seed = install / "bin/qqc"
    shutil.copy2(qq, outer / "bin/qq")
    shutil.copy2(install / "std/math.qq", outer / "std/math.qq")
    (install / "target/release/qqc").rename(seed)
    (install / "share/qq").mkdir(parents=True)
    (install / "std").rename(install / "share/qq/std")
    source = work / "nested.qq"
    source.write_text("import std/default_sdk\nvalue() uint: default_sdk.sdk_value()\n", encoding="utf-8")
    failures = []

    def run(compiler, *args):
        return subprocess.run([compiler, *args], cwd=work, env=compiler_settings(None),
                              capture_output=True, text=True, timeout=30)

    def check_inner(compiler):
        result = run(compiler, "check", "--json", source.name)
        if result.returncode or result.stderr or not json.loads(result.stdout).get("ok"):
            failures.append(f"nested install {compiler.name} check: {result!r}")

    for compiler in (qq, seed):
        check_inner(compiler)
        result = run(compiler, "std", "--json", "std/default_sdk")
        data = json.loads(result.stdout) if result.returncode == 0 else {}
        if result.stderr or [m["name"] for m in data.get("modules", [])] != ["default_sdk"]:
            failures.append(f"nested install {compiler.name} std: {result!r}")

    # Without a sibling compiler the seed can still check, but must not delegate to the outer checkout.
    qq.unlink()
    check_inner(seed)
    result = run(seed, "std", "--json", "std/math")
    if result.returncode != 2 or result.stdout or "build bin/qq" not in result.stderr:
        failures.append(f"seed-only install std: {result!r}")
    print(f"nested install: {6 - len(failures)}/6 passed")
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("qq", "qqc"):
        parser.add_argument(f"--{flag}", type=lambda arg: Path(arg).resolve(), required=True)
    parser.add_argument("--std", type=Path, default=Path("std"))
    args = parser.parse_args()
    if os.name != "posix":
        print("Configured SDK symlink check skipped outside POSIX")
        return

    with tempfile.TemporaryDirectory(prefix="qq sdk selection ") as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        chosen = work / "chosen"
        (root / "physical" / "version" / "child").mkdir(parents=True)
        for folder, mod in (
            (root / "physical" / "version" / "release" / "sdk", "physical_sdk"),
            (root / "lexical" / "sdk", "lexical_sdk"),
            (root / "install" / "std", "default_sdk"),
            (chosen, "chosen_sdk"),
        ):
            folder.mkdir(parents=True)
            (folder / f"{mod}.qq").write_text("sdk_value() uint: 6\n", encoding="utf-8")
        (work / "jump").symlink_to("../physical/version/child", target_is_directory=True)
        (work / "release").symlink_to("../lexical", target_is_directory=True)
        (work / "selected-link").symlink_to("chosen", target_is_directory=True)

        install = root / "install"
        shutil.copytree(args.std, install / "std", symlinks=True, dirs_exist_ok=True)
        (chosen / "str.qq").write_text("struct Buf: len uint\n", encoding="utf-8")
        (chosen / "vec.qq").write_text("struct Vec<T>: ptr *T, len uint\n", encoding="utf-8")
        failures = []
        for src, dest in ((args.qq, install / "bin" / "qq"),
                          (args.qqc, install / "target" / "release" / "qqc")):
            dest.parent.mkdir(parents=True)
            shutil.copy2(src, dest)
            failures += check(dest, work, chosen, install / "std")
        failures += check_watch(install / "bin" / "qq", work)
        failures += check_nested_install(install, work)

    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
