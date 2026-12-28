"""Keep record defaults readable and valid in both signature exporters."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


RECORDS = "struct Range: start, end uint\nstruct Config: range Range\n"
INPUTS = {
    "nested": ".{range=.{start=1+1,end=7}}",
    "empty": ".{}",
    "positional": ".{.{2,7}}",
    "named": "Config{range=.{start=2,end=7}}",
    "generic": ".{range=Range{start=2,end=7}}",
    "optional": ".{}",
}
EXPECTED = {
    "nested": ".{range=.{start=(1 + 1), end=7}}",
    "empty": ".{}",
    "positional": ".{.{2, 7}}",
    "named": "Config{range=.{start=2, end=7}}",
    "generic": ".{range=Range{start=2, end=7}}",
    "optional": ".{}",
}


def source(defaults):
    rows = []
    for name, value in defaults.items():
        head = "generic<T>(value T, " if name == "generic" else f"{name}("
        ty = "?Config" if name == "optional" else "Config"
        rows.append(f"{head}c {ty}={value}) uint: 0\n")
    return RECORDS + "".join(rows)


def run(compiler, root, *args):
    result = subprocess.run(
        [compiler, *args], cwd=root, env=dict(os.environ, QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode or result.stderr:
        raise AssertionError((compiler, args, result.returncode, result.stderr, result.stdout))
    return result.stdout


def defaults_from_json(compiler, root, file, *flags):
    output = run(compiler, root, "sigs", "--json", "--no-deps", *flags, file)
    module, = json.loads(output)["modules"]
    return {f["name"]: f["params"][-1]["default"] for f in module["fns"]}


def verify(compiler, root):
    actual = defaults_from_json(compiler, root, "api.qq")
    layout = defaults_from_json(compiler, root, "api.qq", "--layout")
    if actual != EXPECTED or layout != EXPECTED:
        raise AssertionError((compiler, actual, layout, EXPECTED))
    text = run(compiler, root, "sigs", "--no-deps", "api.qq")
    if "empty(c Config = .{}) uint" not in text.splitlines():
        raise AssertionError((compiler, text))
    (root / "roundtrip.qq").write_text(source(actual), encoding="utf-8")
    run(compiler, root, "check", "roundtrip.qq")
    roundtrip = defaults_from_json(compiler, root, "roundtrip.qq")
    if roundtrip != EXPECTED:
        raise AssertionError((compiler, roundtrip, EXPECTED))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-sigs-record-defaults-") as tmp:
        root = Path(tmp)
        (root / "api.qq").write_text(source(INPUTS), encoding="utf-8")
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            verify(compiler, root)
    print("Record default signatures agree and round-trip")


if __name__ == "__main__":
    main()
