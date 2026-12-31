#!/usr/bin/env python3
"""Check which shared payloads can use a lock at the written call."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from scfg_cutover_report import check_report
from test_e134_binding_diagnostics import CASES, ROOT, ZONE

GENERIC = "non-Send value transferred across thread boundary"


def cases(root):
    for name in ("array_field", "mixed_lock", "nosync_handle"):
        body, expected = CASES[name]
        yield name, ZONE + body, expected
    body, [(line, col, message)] = CASES["cell_field"]
    source = ZONE.replace("import std/par", "import std/par as threads") + body.replace("par.", "threads.")
    yield "alias", source, [(line, col, message.replace("par.", "threads."))]
    yield "repair", source.replace("threads.shared(", "threads.shared_lock("), []
    for module, exports, lock in (
        ("partial", "shared", "shared_lock from std/par"),
        ("facade", "shared, shared_lock", "facade.shared_lock"),
    ):
        (root / f"{module}.qq").write_text(f"pub import std/par: {exports}\n", encoding="utf-8")
        via = ZONE.replace("import std/par", f"import {module}") + body.replace("par.", f"{module}.")
        yield module, via, [(line, col, message.replace("par.shared_lock", lock))]
    for order, fields in enumerate(("data Zone, flag Flag", "flag Flag, data Zone")):
        yield f"cleanup_{order}", ZONE + f"""mut count uint=0
struct Flag: n uint
Flag.close() uses state: count+=n
struct Job: {fields}
share(job Job) uses alloc state sync:
 use s=par.shared(job)
 _=s.strong_count()
""", [(10, 8, GENERIC)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--stage0", type=Path)
    args = parser.parse_args()
    cli = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-shared-") as tmp:
        for name, source, expected in cases(Path(tmp)):
            path = Path(tmp) / f"check_{name}.qq"
            path.write_text(source, encoding="utf-8")
            check = [cli, "check", "--no-cache", "--json"]
            options = dict(cwd=tmp, timeout=20, capture_output=True, text=True,
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")))
            if name in ("alias", "partial", "facade"):
                for driver in filter(None, (cli, args.stage0)):
                    plain = subprocess.run([driver.resolve(), *check[1:], path.name], **options)
                    errors = json.loads(plain.stdout)["errors"]
                    actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors if e["file"] == path.name]
                    wanted = [("E134", *row) for row in expected]
                    if plain.returncode != 1 or actual != wanted or plain.stderr:
                        raise AssertionError((driver, name, expected, errors, plain.stderr))
            result = subprocess.run([*check, "--safety-cfg-cutover",
                                     "--fix", "--dry-run", path.name], **options)
            rows = check_report(json.loads(result.stdout), result.returncode, require_solver_work=True)
            local = [row for row in rows if row["file"] == path.name]
            wanted = []
            for line, col, msg in expected:
                site = {"file": path.name, "line": line, "col": col}
                wanted.append({"code": "E134", "level": "error", **site, "msg": msg, "mutation": site, "binding": site})
            if local != wanted or result.returncode != int(bool(expected)) or result.stderr:
                raise AssertionError((name, wanted, rows, result.stderr))
    print("PASS shared read diagnostics and lock advice")


if __name__ == "__main__":
    main()
