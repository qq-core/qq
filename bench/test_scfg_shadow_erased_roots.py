#!/usr/bin/env python3
"""Match erased conversion findings to the bodies selected for shadow replay."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import GateError, check_report
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import GateError, check_report
    from scfg_test_args import parse_compilers


ROOT = Path(__file__).resolve().parents[1]
ERASED = """make() (OwnedFn(Fn(str))) uses alloc:
 data byte[2]=[65,66]
 move |visit| { visit(data) }
other():
 read Fn(str)=|s| { _=s.len }
"""
GLOBAL = """mut handler OwnedFn(Fn(str))=if true { data byte[2]=[65,66]; move |visit| { visit(data) } } else { move |visit| { _=visit } }
other():
 read Fn(str)=|s| { _=s.len }
"""
GROUPS = ("prs", "load", "lsp", "arena")


def check(binary, folder, roots, mode="shadow"):
    env = dict(os.environ, QQ_STD=str(folder / "std"))
    result = subprocess.run(
        [str(binary), "check", "--no-cache", "--json", f"--safety-cfg-{mode}", *roots],
        cwd=folder, env=env, capture_output=True, text=True, timeout=30,
    )
    data = json.loads(result.stdout)
    report = data[f"safety_cfg_{mode}"]
    if not report["summaries_converged"] or report["findings_truncated"]:
        raise GateError(f"{binary} has incomplete {mode} analysis for {roots}")
    return result.returncode, data, report


def sites(folder, findings):
    return [(row["code"], (folder / row["file"]).resolve()) for row in findings]


def shadow(binary, folder, roots, files, *, functions=None, globals_count=0, ok=True):
    status, data, report = check(binary, folder, roots)
    if (status not in (0, 1) or data["ok"] is not (status == 0)
            or report["ok"] is not ok or report["replay_ok"] is not ok or (report["ops"] > 0) != ok):
        raise GateError(f"{binary} has unexpected shadow status for {roots}")
    total = report["fns_total"]
    if (report["fns_solved"], report["fns_converged"]) != (total, total):
        raise GateError(f"{binary} has incomplete function coverage for {roots}")
    if functions is None:
        if total <= 0:
            raise GateError(f"{binary} replayed no functions for {roots}")
    elif total != functions:
        raise GateError(f"{binary} replayed {total} functions for {roots}, expected {functions}")
    globals_checked = (report["globals_total"], report["globals_solved"], report["globals_converged"])
    if globals_checked != (globals_count,) * 3:
        raise GateError(f"{binary} has unexpected global coverage {globals_checked} for {roots}")
    found = sites(folder, [{"code": row["code"], **row["primary"]} for row in report["findings"]])
    if sorted(found) != sorted(("E122", folder / f) for f in files):
        raise GateError(f"{binary} has unexpected shadow findings {found} for {roots}")
    return report


def cutover(binary, folder, roots, files):
    status, data, report = check(binary, folder, roots, mode="cutover")
    rows = check_report(data, status, require_solver_work=True)
    if status != 1 or not report["frontend_ok"]:
        raise GateError(f"{binary} has unexpected cutover status for {roots}")
    found = sites(folder, [row for row in rows if row["level"] == "error"])
    if sorted(found) != sorted(("E122", folder / f) for f in files):
        raise GateError(f"{binary} has unexpected cutover findings {found} for {roots}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = ROOT / "target/release/qqc", ROOT / "bin/qq"
    binaries, mode = parse_compilers(parser, defaults=defaults)
    with tempfile.TemporaryDirectory(prefix="scfg_shadow_erased_") as tmp:
        folder = Path(tmp).resolve()
        sdk = folder / "std"
        sdk.mkdir()
        (sdk / "probe.qq").write_text(ERASED)
        (sdk / "global_only.qq").write_text("mut g=0\n")
        (sdk / "empty.qq").write_text("")
        (sdk / "global_handler.qq").write_text(GLOBAL)
        (folder / "import_only.qq").write_text("import std/probe\n")
        (folder / "user.qq").write_text("import std/probe\nmain() uint: 1\n")
        (folder / "local.qq").write_text("import std/probe\n" + ERASED + "main() uint: 1\n")
        (folder / "ordinary.qq").write_text("mut g=0\n" + ERASED)
        for name in GROUPS:
            (folder / f"{name}.qq").write_text("value() uint: 1\n")
        compiler = (
            "import std/probe\nimport ordinary\n" + "".join(f"import {name}\n" for name in GROUPS)
            + "main() uint: prs.value()\n"
        )
        (folder / "compiler.qq").write_text(compiler)
        (folder / "compiler_global.qq").write_text("import std/global_handler\n" + compiler)
        sdk_root = "std/probe.qq"
        for binary in binaries:
            shadow(binary, folder, ["user.qq"], [], functions=1)
            shadow(binary, folder, ["import_only.qq"], [], functions=0, ok=False)
            shadow(binary, folder, [sdk_root], [sdk_root])
            shadow(binary, folder, ["local.qq"], ["local.qq"])
            shadow(binary, folder, ["std/global_only.qq"], [], functions=0, globals_count=1)
            shadow(binary, folder, ["std/empty.qq"], [], functions=0, ok=False)
            full = shadow(binary, folder, ["compiler.qq"], [], functions=4, globals_count=1)
            explicit = shadow(binary, folder, ["compiler.qq", sdk_root], [sdk_root], globals_count=1)
            if full["groups"] != explicit["groups"]:
                raise GateError(f"{binary} changed replay groups when the SDK root was explicit")
            shadow(binary, folder, ["compiler_global.qq"], ["std/global_handler.qq"], functions=4, globals_count=2)
            cutover(binary, folder, ["user.qq"], [sdk_root])
            cutover(binary, folder, ["compiler.qq"], [sdk_root, "ordinary.qq"])
    print(f"PASS 11 {mode} erased-conversion shadow and cutover checks")


if __name__ == "__main__":
    main()
