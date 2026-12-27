"""Replay the E104 payload insertion in the declaring module."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


STD = Path(__file__).resolve().parents[1] / "std"
DECL = "struct Row: n uint\n"
READ = "f() uint!gone: fail bad(api.Row{1})\n"
PRIVATE = "struct _Row: n uint\nread() uint!bad(_Row): fail bad(_Row{1})\n"

CASES = (
    (
        "scoped",
        {"data/shapes.qq": DECL},
        "import data/shapes as _api\nstruct Row: n bool\nf() uint!gone: fail bad(_api.Row{1})\n",
        "|bad(_api.Row)",
    ),
    (
        "default_alias",
        {"data/shapes.qq": DECL},
        "import data/shapes\nf() uint!gone: fail bad(shapes.Row{1})\n",
        "|bad(shapes.Row)",
    ),
    (
        "reexport",
        {"schema.qq": DECL, "bridge.qq": "pub import schema: Row\n"},
        "import bridge as api\n" + READ,
        "|bad(api.Row)",
    ),
    (
        "nested",
        {"schema.qq": "struct Row<T>: n T\n", "flags.qq": "enum Flag: Off, On\n"},
        "import schema as zed\nimport schema as api\nimport flags as opt\n"
        "f() uint!gone: fail bad((zed.Row<uint>{1}, opt.Flag.On))\n",
        "|bad((api.Row<uint>, opt.Flag))",
    ),
    (
        "source_qualifier",
        {"if.qq": DECL},
        'import "if"\nimport "if" as shape\nf() uint!gone: fail bad(shape.Row{1})\n',
        "|bad(shape.Row)",
    ),
    (
        "local",
        {},
        "struct _Row: n uint\nf() uint!gone: fail bad(_Row{1})\n",
        "|bad(_Row)",
    ),
    (
        "unnameable",
        {"schema.qq": PRIVATE},
        "import schema as api\nf(stop bool) uint!gone:\n if stop: fail stop\n api.read()?\n",
        None,
    ),
    (
        "specialized",
        {},
        "f<T>(value T) uint!gone: fail bad(value)\ng() uint!gone: f<uint>(1)?\n",
        None,
    ),
    ("bare", {}, "f() uint!gone: fail stop\n", "|stop"),
    ("bare_alias", {}, "type stop=other\nf() uint!gone: fail stop\n", None),
    ("typed_alias", {}, "type stop=other\nf() uint!gone: fail stop(1)\n", "|stop(uint)"),
    (
        "callback_alias",
        {"schema.qq": "type Set=stop\n", "a.qq": "type stop=one\n", "b.qq": "type stop=two\n"},
        "import schema\nimport a: stop\nimport b: stop\nf(x fn() uint!schema.Set) uint!gone: fail bad(x)\n",
        None,
    ),
    (
        "callback_parameter",
        {"schema.qq": DECL},
        "import schema as api\nf(x fn(api.Row) uint!stop) uint!gone: fail bad(x)\n",
        "|bad(fn(api.Row) uint!stop)",
    ),
    (
        "callback_effects",
        {},
        "f(x fn(OwnedFn() (OwnedFn() uint) uses mem)) uint!gone: fail bad(x)\n",
        "|bad(fn(OwnedFn() (OwnedFn() uint) uses mem))",
    ),
    (
        "callback_lowercase_return", {},
        "struct leaf: n uint\nf(cb fn() -> leaf) uint!gone: fail bad(cb)\n",
        "|bad(fn() -> leaf)",
    ),
    (
        "callback_lowercase_grouped_return", {},
        "struct leaf: n uint\nf(cb fn() -> (leaf, uint)) uint!gone: fail bad(cb)\n",
        "|bad(fn() -> (leaf, uint))",
    ),
    (
        "callback_qualified_lowercase_return", {"schema.qq": "struct leaf: n uint\n"},
        "import schema as api\nf(cb fn() -> api.leaf) uint!gone: fail bad(cb)\n",
        "|bad(fn() -> api.leaf)",
    ),
    (
        "inferred_lowercase_generic", {},
        "struct leaf: n uint\nstruct Box<T>: item T\nbox<T>(x T) Box<T>: .{x}\n"
        "f(x: leaf) uint!gone: fail bad(box(x))\n",
        None,
    ),
    ("scalar", {}, "f() uint!gone: fail bad(1)\n", "|bad(uint)"),
    ("nested_optional", {}, "f(x ? ?uint) uint!gone: fail bad(x)\n", "|bad(? ?uint)"),
)


def check(compiler, source, status):
    result = subprocess.run(
        [compiler, "check", "--no-cache", "--json", source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(STD)), capture_output=True, check=False, timeout=20,
    )
    assert result.returncode == status and not result.stderr, (compiler, source, result)
    report = json.loads(result.stdout)
    assert report["ok"] is (status == 0), (compiler, source, report)
    return report.get("errors", [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", required=True, type=Path)
    parser.add_argument("--qq", required=True, type=Path)
    args = parser.parse_args()
    compilers = tuple(dict.fromkeys((args.qqc.resolve(), args.qq.resolve())))
    with tempfile.TemporaryDirectory(prefix="qq-payload-repair-") as directory:
        for name, modules, program, insertion in CASES:
            root = Path(directory) / name
            root.mkdir()
            for filename, text in modules.items():
                path = root / filename
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(text, encoding="utf-8")
            source = root / "main.qq"
            original = program.encode()
            for compiler in compilers:
                source.write_bytes(original)
                errors = check(compiler, source, 1)
                assert [error["code"] for error in errors] == ["E104"], (compiler, name, errors)
                fix = errors[0].get("fix")
                if insertion is None:
                    assert fix is None, (compiler, name, fix)
                    continue
                assert fix is not None and fix["new"] == insertion, (compiler, name, fix)
                lo, hi = fix["p"]
                assert original[lo:hi] == fix["old"].encode(), (compiler, name, fix)
                source.write_bytes(original[:lo] + fix["new"].encode() + original[hi:])
                assert check(compiler, source, 0) == []
    print(f"Checked {len(compilers)} compiler builds across {len(CASES)} cases. All E104 edits recheck cleanly.")


if __name__ == "__main__":
    main()
