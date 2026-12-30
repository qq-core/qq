#!/usr/bin/env python3
"""Check that all binary serde entry points reject unsupported types."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
IMPORTS = "import std/serde\nimport std/str\nimport std/vec\n"
SHADE = "enum Shade: red, blue\n"
CASES = (
    ("enum", SHADE, "Shade", " v=Shade.red\n", ""),
    ("slice", "", "const []byte", " data byte[2]=[0,1]\n v const []byte=data[..]\n", ""),
    ("absent_enum", SHADE, "?Shade", " v ?Shade=none\n", r"\0"),
    (
        "nested_optional", SHADE + "struct Header: lead byte, meta (byte,?Shade), tail byte\n", "Header",
        " shade ?Shade=none\n v=Header{lead=1 meta=(3 as byte,shade) tail=2}\n", r"\x01\x03\0\x02",
    ),
    ("empty_array", SHADE, "Shade[0]", " v Shade[0]\n", ""),
    ("vector", "", "vec.Vec<int>", " v=vec.new<int>()\n", ""),
    ("pointer", "", "*int", " x int=1\n v=&x\n", ""),
    ("absent_pointer_record", "struct Field: p const *int\n", "?Field", " v ?Field=none\n", r"\0"),
    ("record_pointer", "struct Header: tag byte, p *int\n", "Header", " x int=1\n v=Header{tag=1 p=&x}\n", ""),
    (
        "nested_pointer", "struct Field: p *int\nstruct Header: tag byte, inner Field\n", "Header",
        " x int=1\n v=Header{tag=1 inner=Field{p=&x}}\n", "",
    ),
)
DIAGNOSTIC = ("E116", "serde binary format does not support this type")


def cases():
    for name, declarations, ty, setup, wire in CASES:
        prefix = IMPORTS + declarations + "!main() uses alloc:\n"
        yield name, "to_bin", prefix + setup + " out=str.buf_new()\n serde.to_bin(&v,&out)\n"
        yield name, "to_bin_buf", prefix + setup + " _=serde.to_bin_buf(&v)\n"
        yield name, "to_bin_checked", prefix + setup + " out=str.buf_new()\n serde.to_bin_checked(&v,&out)?\n"
        yield name, "to_bin_checked_buf", prefix + setup + " _=serde.to_bin_checked_buf(&v)?\n"
        yield name, "from_bin", prefix + f' _=serde.from_bin<{ty}>("{wire}")?\n'
        yield name, "from_bin_into", prefix + setup + f' serde.from_bin_into("{wire}",&v)?\n'


def require(condition: bool, details: tuple) -> None:
    if not condition:
        raise AssertionError(details)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    child_env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    checked = 0
    with tempfile.TemporaryDirectory(prefix="qq-serde-binary-types-") as tmp:
        for name, api, text in cases():
            source = Path(tmp) / f"{name}_{api}.qq"
            source.write_text(text, encoding="utf-8")
            for cli in (args.qqc.resolve(), args.qq.resolve()):
                for flags in ([], ["--safety-cfg-cutover"]):
                    check = subprocess.run(
                        [str(cli), "check", "--json", *flags, source.name],
                        cwd=tmp, env=child_env, capture_output=True, text=True, timeout=20,
                    )
                    require(check.returncode == 1, (cli, name, api, flags, check))
                    report = json.loads(check.stdout)
                    errors = report["errors"]
                    diagnostics = [(item["code"], item["msg"]) for item in errors]
                    require(report["ok"] is False and diagnostics[:1] == [DIAGNOSTIC],
                            (cli, name, api, flags, errors))
                    require(Path(errors[0]["file"]).name == source.name and errors[0]["line"] == text.count("\n"),
                            (cli, name, api, flags, errors))
                    if name == "nested_pointer" and api.startswith("from_bin"):
                        # Creating a staged record can also report its non-null pointer.
                        require(all(item["code"] == "E133" for item in errors[1:]), (cli, name, api, flags, errors))
                    else:
                        require(len(errors) == 1, (cli, name, api, flags, errors))
                    checked += 1
    print(f"PASS {checked} binary serde type checks in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
