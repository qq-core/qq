#!/usr/bin/env python3
"""Carry a checked global initializer's package through reads from multiple package aliases."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_global_routes import expect, prepare, run
from test_pkg_audit_routes import ROOT, check_rows


def check(compiler, base, named, native, scoped=False):
    project = AuditProject(base, compiler, compiler)
    source = prepare(project, leaf_first=named, read_global=True)
    leaf = base / "outer/bridge/leaf"
    record = leaf / "origin/record.qq"
    record.write_text(record.read_text() + "R.read(p *uint) uint uses mem: p[0]+x\n")
    helper = leaf / "helper.qq"
    body = helper.read_text()
    if not named:
        body = body.replace("initial_value.make()", "local_value.make()")
    if scoped:
        body = body.replace("initial_value.make()", "value=initial_value.make(); value")
        body += "mut copied local_value.R=trust { value=initial_value.make(); value.x+=1; value }\n"
    helper.write_text(body)
    text = source.read_text().replace("uses state:", "uses state mem:").replace(
        " 50\n", " p=&n\n _=a.saved.read(p)\n b.saved.read(p)\n"
    )
    if scoped:
        text = text.replace(" b.saved.read(p)", " b.copied.x==42 else return 33\n b.copied.read(p)")
    source.write_text(text)
    project.run("sync")
    project.run("check")
    status = 51 if scoped else 50
    if native:
        run(project, [compiler, "run", "-t", "interp"], status)
        binary = project.base / "verified"
        run(project, [compiler, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", binary], 0)
        run(project, [binary], status)
    expected = expect(named)
    if scoped:
        for pkg, prefix in (("bridge", "leaf/"), ("leaf", "")):
            expected.extend((pkg, cap, prefix + "helper.qq", 4, "helper.copied") for cap in ("mem", "trust"))
    if named:
        mounts = (("origin", ""),)
    else:
        mounts = (("bridge", "leaf/origin/"), ("leaf", "origin/"))
    expected.extend((pkg, "mem", prefix + "record.qq", 7, "record.R.read") for pkg, prefix in mounts)
    check_rows(project, expected, text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-audit-global-init-") as folder:
        for named in (True, False):
            check(args.qq.resolve(), Path(folder) / str(named), named, args.native)
        check(args.qq.resolve(), Path(folder) / "scoped", True, args.native, scoped=True)
    print("PASS named, relative and scoped global initializer values through two access aliases")
