#!/usr/bin/env python3
"""Keep package provenance when a direct return exceeds the audit call cache."""

import argparse
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject as Project
from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, check_receiver, packages


_FORWARD = "forward(shapes a.R[3],value a.R) a.R: value\n"
_EXPLICIT = _FORWARD.replace(": value", ": return value")
_ENTRY = """main() uint uses mem:
 x=9
 p=&x
 _=a.safe(p)+b.safe(p)+c.safe(p)
"""
_SHAPES = tuple("[" + ",".join(f"{alias}.make()" for alias in row) + "]"
                for row in product("abc", repeat=3))
_CASES = (
    ("last available context", _FORWARD, 15, 15, "c.make()", "c"),
    ("new context beyond the limit", _FORWARD, 16, 16, "c.make()", "c"),
    ("previously cached context", _FORWARD, 16, 0, "b.make()", "b"),
    ("explicit return with reordered arguments", _EXPLICIT, 16, 16, "c.make()", "c"),
    ("joined input beyond the limit", _FORWARD, 16, 16, "if *p==0: a.make() else: c.make()", "ac"),
)


def _program(decl, warm, shape, value, *, warm_args="b.make()", raw=True):
    prime = "".join(f" _=forward({_SHAPES[i]},{warm_args})\n" for i in range(warm))
    named = decl == _EXPLICIT
    args = f"value={value},shapes={_SHAPES[shape]}" if named else f"{_SHAPES[shape]},{value}"
    result = " value.read(p)\n" if raw else " value.x+b.safe(p)\n"
    return _RECEIVER_IMPORTS + decl + _ENTRY + prime + f" value=forward({args})\n" + result


def verify(project, safe):
    program = packages(project, False)
    failed = []
    for i, (label, decl, warm, shape, value, routes) in enumerate(_CASES):
        text = _program(decl, warm, shape, value)
        program.write_text(text)
        if i == 0:
            project.run("sync")
        project.run("check")
        try:
            check_receiver(project, label, routes)
        except AssertionError as exc:
            failed.append(exc.args[0])

    # The new context can drop an owner even when its body only returns another argument.
    guard = _FORWARD.replace("value a.R", "value a.R,guard a.Guard")
    program.write_text(_program(guard, 16, 16, "c.make(),c.Guard{1}", warm_args="b.make(),b.Guard{1}", raw=False))
    project.run("check")
    rows = project.run("pkg-audit")
    close = {"package": "outer", "capability": "trust", "required_by": [
        {"function": "helper.Guard.close", "file": "bridge/leaf/helper.qq", "line": 7},
    ]}
    if close not in rows:
        failed.append(("owned parameter cleanup", rows, close))

    program.write_text(_program(_FORWARD, 16, 16, "c.make()"))
    project.doc.write_text(project.doc.read_text().split("[allow-unsafe]", 1)[0])
    project.run("check", fail=("[allow-unsafe]", "mem", "R.read"))
    try:
        check_receiver(project, "audit with a missing grant", "c")
    except AssertionError as exc:
        failed.append(exc.args[0])
    project.run("check", fail=("[allow-unsafe]", "mem", "R.read"))

    safe_program = packages(safe, False)
    helper = safe.base / "outer/bridge/leaf/helper.qq"
    helper.write_text(helper.read_text().split("R.read(", 1)[0])
    safe.doc.write_text(safe.doc.read_text().split("[allow-unsafe]", 1)[0])
    safe_program.write_text(_program(_FORWARD, 16, 16, "c.make()", raw=False))
    safe.run("sync")
    safe.run("check")
    rows = safe.run("pkg-audit")
    if rows != []:
        failed.append(("safe pointers without grants", rows, []))
    if failed:
        raise AssertionError(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    qq = parser.parse_args().qq.resolve()
    with TemporaryDirectory(prefix="qq-audit-context-limit-") as folder:
        root = Path(folder)
        verify(Project(root / "routes", qq, qq), Project(root / "safe", qq, qq))
    print("PASS package provenance at the audit context limit")


if __name__ == "__main__":
    main()
