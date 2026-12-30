#!/usr/bin/env python3
"""Attribute startup effects to the roots that reach a global declaration."""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_routes import ROOT, check_rows, packages

RECORD = """struct R: x uint
safe(p *uint) uint: *p
make() R uses mem:
 n=41
 p=&n
 R{p[0]}
"""


def prepare(project, *, leaf_first, read_global):
    main = packages(project, False)
    leaf = project.base / "outer/bridge/leaf"
    origin = leaf / "origin"
    origin.mkdir()
    (origin / "qq.toml").write_text('name="origin"\nversion="1.0.0"\n')
    (origin / "lib.qq").write_text("unused() uint: 0\n")
    (origin / "record.qq").write_text(RECORD)
    manifest = leaf / "qq.toml"
    manifest.write_text(manifest.read_text() + '[deps]\norigin={path="origin"}\n')
    (leaf / "helper.qq").write_text(
        'import "./origin/record.qq" as local_value\n'
        'import origin/record as initial_value\n'
        'mut saved local_value.R=trust { initial_value.make() }\n'
    )
    imports = ["import bridge/leaf/helper as a", "import leaf/helper as b"]
    if leaf_first:
        imports.reverse()
    main.write_text(
        "\n".join(imports) + "\n"
        "import outer/bridge/leaf/origin/record as outer_value\n"
        "main() uint uses state:\n n=9\n if outer_value.safe(&n)!=9: return 30\n"
        + (" a.saved.x==41 else return 31\n b.saved.x==41 else return 32\n" if read_global else "")
        + " 50\n"
    )
    project.doc.write_text(project.doc.read_text() + 'origin=["all"]\n')
    return main


def expect(leaf_first):
    rows = []
    for key, prefix in (("bridge", "leaf/"), ("leaf", "")):
        rows.append((key, "trust", prefix + "helper.qq", 3, "helper.saved"))
        if leaf_first:
            rows.append((key, "mem", prefix + "helper.qq", 3, "helper.saved"))
        else:
            rows.append((key, "mem", prefix + "origin/record.qq", 6, "record.make"))
    if leaf_first:
        rows.append(("origin", "mem", "record.qq", 6, "record.make"))
    return rows


def run(project, args, expected):
    done = subprocess.run(args, cwd=project.app, env=project.config, capture_output=True, text=True, timeout=30)
    if done.returncode != expected or done.stderr:
        raise AssertionError((args, done))


def check(compiler, base, leaf_first, read_global, native):
    project = AuditProject(base, compiler, compiler)
    source = prepare(project, leaf_first=leaf_first, read_global=read_global)
    project.run("sync")
    project.run("check")
    if native:
        run(project, [compiler, "run", "-t", "interp"], 50)
        binary = project.base / "verified"
        run(project, [compiler, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", binary], 0)
        run(project, [binary], 50)
    lock = project.app / "qq.lock"
    before = (project.doc.read_bytes(), lock.read_bytes())
    rows = check_rows(project, expect(leaf_first), source.read_text())
    if before != (project.doc.read_bytes(), lock.read_bytes()):
        raise AssertionError("the audit changed the package inputs")
    if leaf_first:
        project.doc.write_text(project.doc.read_text().replace('origin=["all"]\n', ""))
        denial = project.run("check", fail=("[allow-unsafe]", "origin"))
        if "origin" not in denial["errors"][0]["msg"] or project.run("pkg-audit") != rows:
            raise AssertionError(denial)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-audit-global-routes-") as folder:
        for leaf_first in (False, True):
            for read_global in (False, True):
                case = Path(folder) / f"{leaf_first}-{read_global}"
                check(args.qq.resolve(), case, leaf_first, read_global, args.native)
    print("PASS four startup provenance cases with and without a global read")
