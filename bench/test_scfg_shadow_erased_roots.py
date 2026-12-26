#!/usr/bin/env python3
"""Match erased conversion findings to the bodies selected for shadow replay."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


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
    assert report["summaries_converged"] and not report["findings_truncated"], (binary, roots, data)
    return result.returncode, data, report


def sites(folder, findings):
    return [(row["code"], (folder / row["file"]).resolve()) for row in findings]


def shadow(binary, folder, roots, files, *, functions=None, globals_count=0, ok=True):
    status, data, report = check(binary, folder, roots)
    assert status == int(not data["ok"]), (binary, roots, data)
    assert report["ok"] == report["replay_ok"] == ok, (binary, roots, report)
    assert report["fns_total"] == report["fns_solved"] == report["fns_converged"], (binary, roots, report)
    if functions is None:
        assert report["fns_total"] > 0, (binary, roots, report)
    else:
        assert report["fns_total"] == functions, (binary, roots, report)
    assert report["globals_total"] == report["globals_solved"] == report["globals_converged"] == globals_count, (
        binary, roots, report)
    assert (report["ops"] > 0) == ok, (binary, roots, report)
    found = sites(folder, [{"code": row["code"], **row["primary"]} for row in report["findings"]])
    assert sorted(found) == sorted(("E122", folder / f) for f in files), (binary, roots, report)
    return report


def cutover(binary, folder, roots, files):
    status, data, report = check(binary, folder, roots, mode="cutover")
    assert status == 1 and not data["ok"] and report["complete"], (binary, roots, data)
    assert report["legacy_safety_runs"] == 0, (binary, roots, data)
    assert sorted(sites(folder, data["errors"])) == sorted(("E122", folder / f) for f in files), (
        binary, roots, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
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
            assert full["groups"] == explicit["groups"], (binary, full, explicit)
            shadow(binary, folder, ["compiler_global.qq"], ["std/global_handler.qq"], functions=4, globals_count=2)
            cutover(binary, folder, ["user.qq"], [sdk_root])
            cutover(binary, folder, ["compiler.qq"], [sdk_root, "ordinary.qq"])
    print("PASS 11 paired erased-conversion shadow and cutover checks")


if __name__ == "__main__":
    main()
