#!/usr/bin/env python3
"""Check C record names from module paths and package names."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def run(args, cwd, settings):
    result = subprocess.run(args, cwd=cwd, env=settings, text=True, capture_output=True, timeout=45)
    if result.returncode:
        raise SystemExit(f"{subprocess.list2cmdline(map(os.fspath, args))}\n{result.stdout}{result.stderr}")


def write(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def library(qq, base, settings, name, declarations, function):
    source = base / name / "api.qq"
    write(source, declarations + "\n" + function + "\n")
    archive = source.with_name(f"lib{name}.a")
    run([qq, "build", "-t", "staticlib", "--emit-header", "-o", archive, source], source.parent, settings)
    header = archive.with_suffix(".h").read_text(encoding="utf-8")
    match = re.search(r"^typedef struct ([A-Za-z_]\w*) \1;$", header, re.MULTILINE | re.ASCII)
    if match is None:
        raise AssertionError((archive.with_suffix(".h"), header))
    return archive, match.group(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    args = parser.parse_args()
    qq = args.qq.resolve(strict=True)
    readers = [(tool, std, ext) for name, std, ext in (
        ("clang", "c11", "c"), ("gcc", "c11", "c"), ("clang++", "c++11", "cpp"), ("g++", "c++11", "cpp"),
    ) if (tool := shutil.which(name))]
    if not any(std == "c11" for _, std, _ in readers):
        parser.error("a C11 compiler is required")
    settings = dict(os.environ)
    settings.setdefault("QQ_STD", str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-ffi-module-names-") as tmp:
        base = Path(tmp).resolve()
        settings.update(QQ_HOME=str(base / "home"), QQ_CACHE=str(base / "cache"), QQ_CACHE_DIR=str(base / "checks"))
        record = "struct Sample: value int\n"
        write(base / "dependency/qq.toml", 'name = "wire-types"\nversion = "1.0.0"\n')
        write(base / "dependency/src/lib.qq", record)
        write(base / "project/qq.toml", 'name = "project"\n[deps]\nwire-types = {path = "../dependency"}\n')
        write(base / "quoted/wire-types.qq", record)
        write(base / "plain/wire_types.qq", "struct Sample: value f64\n")
        write(base / "split_left/wire_Bits.qq", record)
        write(base / "split_right/wire.qq", "struct Bits_Sample: value f64\n")
        write(base / "capitalized/Wire.qq", record)
        run([qq, "sync"], base / "project", settings)
        project, common = library(qq, base, settings, "project", 'import "wire-types" as wire',
                                  "read_package(x wire.Sample) int: x.value + 1")
        quoted, repeated = library(qq, base, settings, "quoted", 'import "./wire-types" as wire',
                                  "read_quoted(x wire.Sample) int: x.value + 2")
        plain, normal = library(qq, base, settings, "plain", "import wire_types as wire",
                                "read_plain(x wire.Sample) f64: x.value")
        if normal != "wire_types_Sample" or common != repeated or common == normal:
            raise AssertionError((common, repeated, normal))
        left, left_type = library(qq, base, settings, "split_left", "import wire_Bits as types",
                                  "read_left(x types.Sample) int: x.value + 3")
        right, right_type = library(qq, base, settings, "split_right", "import wire as types",
                                    "read_right(x types.Bits_Sample) f64: x.value")
        imported, imported_type = library(qq, base, settings, "capitalized", "import Wire as types",
                                          "read_imported(x types.Sample) int: x.value + 4")
        root, root_type = library(qq, base, settings, "root", "struct Wire_Sample: value f64",
                                  "read_root(x Wire_Sample) f64: x.value")
        if right_type != "wire_Bits_Sample" or left_type == right_type:
            raise AssertionError((left_type, right_type))
        if root_type != "Wire_Sample" or imported_type == root_type:
            raise AssertionError((imported_type, root_type))
        archives = (project, quoted, plain, left, right, imported, root)
        for sequence in (archives, archives[::-1]):
            includes = "".join(f'#include "{a.with_suffix(".h").relative_to(base).as_posix()}"\n' for a in sequence)
            body = f"""\
int main(void) {{
    {common} x = {{7}};
    {normal} y = {{6.25}};
    {left_type} left = {{7}};
    {right_type} right = {{6.25}};
    {imported_type} imported = {{7}};
    {root_type} root = {{6.25}};
    return read_package(x) != 8 || read_quoted(x) != 9 || read_plain(y) != 6.25
        || read_left(left) != 10 || read_right(right) != 6.25
        || read_imported(imported) != 11 || read_root(root) != 6.25;
}}
"""
            for tool, std, ext in readers:
                source = base / f"consumer.{ext}"
                write(source, includes + body)
                binary = base / "consumer.exe"
                run([tool, f"-std={std}", "-pedantic-errors", "-Wall", "-Wextra", "-Werror",
                     source, *archives, "-o", binary], base, settings)
                run([binary], base, settings)
        print("PASS composed headers and linked consumers for package and quoted module names")


if __name__ == "__main__":
    main()
