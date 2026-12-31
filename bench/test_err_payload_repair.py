"""Replay the E104 payload insertion in the declaring module."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from query_client import session


STD = Path(__file__).resolve().parents[1] / "std"
DECL = "struct Row: n uint\n"
READ = "f() uint!gone: fail bad(api.Row{1})\n"
PRIVATE = "struct _Row: n uint\nread() uint!bad(_Row): fail bad(_Row{1})\n"

CASES = (
    (
        "peer_and_alias", {"a.qq": DECL},
        "import a as z\nf(x a.Row) uint!gone: fail bad(z.Row{1})\n",
        "|bad(a.Row)",
    ),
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
    (
        "helper_tag", {},
        "detail(x uint) uint: x\nf() uint!gone: fail detail(1)\n",
        None,
    ),
    (
        "propagated_tag", {"src.qq": "read() uint!detail(uint): fail detail(1)\n"},
        "import src\ndetail(x uint) uint: x\nf() uint!gone: src.read()?\n",
        "|detail(uint)",
    ),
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


MAKER = {"dir/schema.qq": DECL, "dir/maker.qq": "import schema\nmake() schema.Row: schema.Row{1}\n"}
CALL = "import dir/maker\nf() uint!gone: fail bad(maker.make())\n"
SELFHOST = (
    ("transitive", {**MAKER, "schema.qq": "struct Row: n bool\n"}, CALL, None),
    ("visible", MAKER, "import dir/schema as data\n" + CALL, "|bad(data.Row)"),
    (
        "manifest_peer", {"qq.toml": 'entry="src/main.qq"\nsrc="src"\n', "left.qq": DECL},
        "f() uint!gone: fail bad(left.Row{1})\n", "|bad(left.Row)",
    ),
    ("keyword_module", {"if.qq": DECL}, 'import "if.qq": Row\nf(x Row) uint!gone: fail bad(x)\n', "|bad(Row)"),
    (
        "ambiguous", {"if.qq": DECL + "make() Row: Row{1}\n", "else.qq": DECL},
        'import "if.qq": Row, make\nimport "else.qq": Row\nf() uint!gone: fail bad(make())\n', None,
    ),
    (
        "implicit_export", {"dir/left.qq": DECL, "api.qq": "pub import dir/left: Row\nrow() Row: Row{1}\n"},
        "f() uint!gone: fail bad(api.row())\n", "|bad(api.Row)",
    ),
    (
        "changed_binding",
        {
            "d/Left.qq": "other() uint: 1\n", "Left.qq": DECL,
            "api.qq": "import Left as d\nrow() d.Row: d.Row{1}\n",
        },
        "import d/Left\nimport api\ng() uint: Left.other()\nf() uint!gone: fail bad(api.row())\n", None,
    ),
    (
        "prelude_order",
        {
            "project.qq": "import d/vec as first\nimport sub/d_vec as second\n",
            "d/vec.qq": "struct Other: n uint\n",
            "sub/d_vec.qq": "other() uint: 1\n",
            "api.qq": "make() Vec<uint> uses alloc: vec.new<uint>()\n",
        },
        "import project\nimport api\nimport sub/d_vec\ng() uint: d_vec.other()\n"
        "f() uint!gone uses alloc: fail bad(api.make())\n",
        None,
    ),
    ("prelude", {}, "f(x Vec<uint>) uint!gone uses alloc: fail bad(x)\n", "|bad(Vec<uint>)"),
)


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check(compiler, source, status):
    result = subprocess.run(
        [compiler, "check", "--no-cache", "--json", source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(STD)), capture_output=True, check=False, timeout=20,
    )
    require(result.returncode == status and not result.stderr, (compiler, source, result))
    report = json.loads(result.stdout)
    require(report["ok"] is (status == 0), (compiler, source, report))
    return report.get("errors", [])


def replay(compiler, source, program, insertion):
    original = program.encode()
    source.write_bytes(original)
    errors = check(compiler, source, 1)
    require([error["code"] for error in errors] == ["E104"], (compiler, source, errors))
    fix = errors[0].get("fix")
    if insertion is None:
        require(fix is None, (source, fix))
        return
    require(fix is not None and fix["new"] == insertion, (source, fix, insertion))
    lo, hi = fix["p"]
    require(original[lo:hi] == fix["old"].encode(), (source, fix))
    source.write_bytes(original[:lo] + fix["new"].encode() + original[hi:])
    require(not check(compiler, source, 0), (source, fix))


def reparse(compiler, source):
    # Keep imports flat so the editor can reparse after renaming the local Vec.
    local = "struct Vec<T>: n T\nh(x Vec<uint>) uint: x.n\n"
    with session(compiler, source.parent, source.name, std=STD) as request:
        for declaration in (local, local.replace("Vec", "Box")):
            text = "import api\n" + declaration + "f() uint!gone uses alloc: fail bad(api.make())\n"
            source.write_text(text, encoding="utf-8")
            fresh = check(compiler, source, 1)
            live = request("c")
            require(not live["ok"] and live["errors"] == fresh, (live, fresh))
            require([e["code"] for e in fresh] == ["E104"] and "fix" not in fresh[0], fresh)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", required=True, type=Path)
    parser.add_argument("--qq", required=True, type=Path)
    args = parser.parse_args()
    compilers = tuple(dict.fromkeys((args.qqc.resolve(), args.qq.resolve())))
    with tempfile.TemporaryDirectory(prefix="qq-payload-repair-") as directory:
        for case in CASES + SELFHOST:
            name, modules, program, insertion = case
            root = Path(directory) / name
            root.mkdir()
            for filename, text in modules.items():
                path = root / filename
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(text, encoding="utf-8")
            source = root / ("src/main.qq" if "qq.toml" in modules else "main.qq")
            source.parent.mkdir(exist_ok=True)
            tools = (args.qq.resolve(),) if case in SELFHOST else compilers
            for compiler in tools:
                replay(compiler, source, program, insertion)
            if name == "prelude_order":
                reparse(args.qq.resolve(), source)
    print(f"PASS {len(CASES)} E104 cases on {len(compilers)} compilers and {len(SELFHOST)} selfhost binding cases")


if __name__ == "__main__":
    main()
