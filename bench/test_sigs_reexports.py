"""Check that signature views include declared public imports."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def check(exe, root):
    def run(*args):
        p = subprocess.run([exe, *args], cwd=root, capture_output=True, text=True,
                           env=dict(os.environ, QQ_NO_CACHE="1"), timeout=30)
        assert p.returncode == 0 and not p.stderr, (exe, args, p.returncode, p.stderr, p.stdout)
        return p.stdout

    expected = [
        {"path": "bridge", "items": ["value", "Row"]},
        {"path": "./nested space/part.qq", "items": ["count"]},
        {"path": "if", "items": ["ready"]},
    ]
    rows = [
        'pub import "bridge": value, Row',
        'pub import "./nested space/part.qq": count',
        'pub import "if": ready',
    ]
    text = "facade.qq\n" + "\n".join(rows) + "\n"
    with_lines = [f"{row}:{line}" for line, row in enumerate(rows, 2)]
    for flags in ((), ("--layout",), ("--pub", "--no-std")):
        args = ("sigs", "--no-deps", *flags)
        actual = run(*args, "facade.qq")
        assert actual == text, (exe, flags, actual)
        module, = json.loads(run(*args, "--json", "facade.qq"))["modules"]
        assert module == {"name": "facade", "reexports": expected}, (exe, flags, module)
        annotated = run(*args, "--lines", "facade.qq").splitlines()
        assert annotated[1:] == with_lines, (exe, flags, annotated)

    all_modules = json.loads(run("sigs", "--json", "facade.qq"))["modules"]
    by_name = {module["name"]: module for module in all_modules}
    assert by_name["facade"]["reexports"] == expected, (exe, by_name["facade"])
    assert by_name["bridge"]["reexports"] == [{"path": "leaf", "items": ["Row", "value"]}], (exe, by_name["bridge"])
    assert all("reexports" not in by_name[name] for name in ("leaf", "helper", "part", "if")), (exe, all_modules)

    (root / "roundtrip.qq").write_text(text.split("\n", 1)[1], encoding="utf-8")
    run("check", "roundtrip.qq")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--qqc", type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-sigs-reexports-") as temp:
        root = Path(temp)
        sources = {
            "leaf.qq": "struct Row: n uint\nvalue() uint: 3\n",
            "helper.qq": "hidden() uint: 0\n",
            "bridge.qq": "pub import leaf: Row, value\n",
            "nested space/part.qq": "count() uint: 2\n",
            "if.qq": "ready() bool: true\n",
            "facade.qq": (
                "import helper: hidden\n"
                "pub import bridge: value, Row\n"
                'pub import "./nested space/part.qq": count\n'
                'pub import "if": ready\n'
            ),
        }
        for name, source in sources.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        for exe in (args.qqc, args.qq):
            check(exe, root)
    print("Public re-export signatures agree")


if __name__ == "__main__":
    main()
