#!/usr/bin/env python3
"""Check payload-aware E112 diagnostics with both compiler frontends."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TIP = "propagate with '?' or handle with 'catch'"
HANDLE = "Use 'catch' here. The caller's declared error set does not cover every tag and payload type"
DECLARED_CALLERS = (
    ("other", "read() catch { bad: 0 }", False),
    ("bad(byte)", "read() catch { bad: 0 }", False),
    ("bad(uint)", "read()?", True),
)
CASES = (
    (
        "typed",
        "read() uint!bad(uint): fail bad(7)\nmain() uint: read()\n",
        f"unhandled error(s) 'bad(uint)': {TIP}",
        2,
        True,
    ),
    (
        "bare",
        "read() uint!bad: fail bad\nmain() uint: read()\n",
        f"unhandled error(s) 'bad': {TIP}",
        2,
        True,
    ),
    (
        "mixed",
        "read() uint!z(byte)|a(uint)|missing: fail z(byte(2))\n"
        "main() uint: read()\n",
        f"unhandled error(s) 'a(uint)|missing|z(byte)': {TIP}",
        2,
        True,
    ),
    (
        "local_alias",
        "type Read=z(byte)|a(uint)|missing\n"
        "read() uint!Read: fail z(byte(2))\nmain() uint: read()\n",
        f"unhandled error(s) 'a(uint)|missing|z(byte)': {TIP}",
        3,
        True,
    ),
    (
        "imported_alias",
        "import dep\nmain() uint: dep.read()\n",
        f"unhandled error(s) 'a(uint)|missing|z(byte)': {TIP}",
        2,
        True,
    ),
    (
        "optional_guard",
        "read() ?uint!bad(uint): fail bad(7)\n"
        "main() uint:\n v=read() else return 3\n v\n",
        f"unhandled error(s) 'bad(uint)': {TIP}",
        3,
        True,
    ),
    (
        "defer",
        "read() uint!bad(uint): fail bad(7)\n"
        "main() uint:\n defer {\n  v=read()\n }\n 0\n",
        "unhandled error(s) 'bad(uint)'. Use 'catch' here. "
        "A 'defer' block cannot propagate errors",
        4,
        False,
    ),
)


def check(exe, case, settings, *flags):
    return subprocess.run(
        [exe, "check", "--json", *flags, str(case)],
        cwd=case.parent,
        env=settings,
        check=False,
        text=True,
        capture_output=True,
        timeout=20,
    )


def run(exe, case, settings, *flags):
    result = check(exe, case, settings, *flags)
    assert result.returncode == 1 and not result.stderr, (exe, result)
    row = json.loads(result.stdout)
    assert not row["ok"] and len(row["errors"]) == 1, (exe, row)
    error, = row["errors"]
    if "--fix" in flags:
        assert bool(row.get("edits")) == bool(error.get("fix")), (exe, row)
    return error["code"], error["line"], error["msg"], error.get("fix")


def check_declared_caller(exe, path, settings, flags):
    for allowed, repair, has_fix in DECLARED_CALLERS:
        header = f"read() uint!bad(uint): fail bad(7)\naction() uint!{allowed}: "
        source = header + "read()\n"
        path.write_text(source, encoding="utf-8")
        msg = f"unhandled error(s) 'bad(uint)': {TIP}" if has_fix else f"unhandled error(s) 'bad(uint)'. {HANDLE}"
        code, line, actual, fix = run(exe, path, settings, *flags, "--fix", "--dry-run")
        assert (code, line, actual) == ("E112", 2, msg), (exe, allowed, actual)
        assert bool(fix) == has_fix, (exe, allowed, fix)
        if fix:
            lo, hi = fix["p"]
            assert source[lo:hi] == fix["old"] and fix["new"] == repair, (exe, allowed, fix)
            source = source[:lo] + fix["new"] + source[hi:]
        else:
            source = header + repair + "\n"
        path.write_text(source, encoding="utf-8")
        result = check(exe, path, settings, *flags)
        assert result.returncode == 0 and not result.stderr, (exe, allowed, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = (args.qqc.resolve(), args.qq.resolve())
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_typed_e112_") as temp:
        root = Path(temp)
        for name, source, expected, line, has_fix in CASES:
            case = root / name / "main.qq"
            case.parent.mkdir()
            if name == "imported_alias":
                (case.parent / "dep.qq").write_text(
                    "type Read=z(byte)|a(uint)|missing\n"
                    "read() uint!Read: fail z(byte(2))\n",
                    encoding="utf-8",
                )
            case.write_text(source, encoding="utf-8")
            expected_diag = ("E112", line, expected)
            for exe in compilers:
                code, actual_line, message, fix = run(exe, case, settings)
                assert (code, actual_line, message) == expected_diag, (exe, name, message)
                assert bool(fix) == has_fix, (exe, name, fix)
                if fix:
                    assert fix["new"] == fix["old"] + "?", (exe, name, fix)
        path = root / "declared_caller.qq"
        for flags in ((), ("--safety-cfg-cutover",)):
            for exe in compilers:
                check_declared_caller(exe, path, settings, flags)
    print(f"PASS {len(CASES) + len(DECLARED_CALLERS)} payload-aware E112 cases in both compilers")


if __name__ == "__main__":
    main()
