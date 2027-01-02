#!/usr/bin/env python3
"""Check compiler output through a symlinked directory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
NATIVE = {
    ("Linux", "x86_64"): "x86_64-linux",
    ("Linux", "aarch64"): "aarch64-linux",
    ("Linux", "riscv64"): "riscv64-linux",
    ("Darwin", "arm64"): "aarch64-darwin",
}


def check_executable(run, source, real, linked, target):
    receipt_dir = real / "receipts"
    receipt_dir.mkdir()
    receipt_link = real / "linked receipts"
    receipt_link.symlink_to(receipt_dir, target_is_directory=True)
    binary = real / "app"
    run("build", "-t", target, "--receipt", linked / "app", "-o", binary, source, expected=2)
    if binary.exists():
        raise RuntimeError("conflicting receipt created an output")
    for output, report in ((binary, receipt_link / "first.json"),
                           (linked / "app", receipt_dir / "second.json")):
        run("build", "--release", "--verify-output", "-t", target, "--receipt", report, "-o", output, source)
        receipt = json.loads(report.read_bytes())
        if not receipt["backend_verified"] or receipt["artifact_sha256"] != hashlib.sha256(output.read_bytes()).hexdigest():
            raise RuntimeError("receipt does not describe the emitted executable")
        if not output.stat().st_mode & stat.S_IXUSR:
            raise RuntimeError("direct output lost its execute permission")
        subprocess.run([output], check=True, timeout=10)
    before = binary.read_bytes()
    run("build", "-t", target, "--receipt", binary, "-o", linked / "app", source, expected=2)
    if binary.read_bytes() != before:
        raise RuntimeError("conflicting receipt changed the executable")


def check_bindings(run, root, work, linked):
    source = root / "exports.qq"
    source.write_text("inc(x word) word: x+1\nmain() {}\n", encoding="utf-8")
    module = work / "app.mjs"
    export = ["--export", "inc"]
    for options in ([], ["--verify-output"]):
        run("build", "-t", "wasm32", "-o", module, *options, *export, source, expected=2,
            diagnostic=b"module and JavaScript binding paths must be distinct")
        if module.exists():
            raise RuntimeError("conflicting JavaScript binding replaced the module")

    if platform.system() in {"Darwin", "Windows"}:
        run("build", "-t", "wasm32", "-o", work / "app.MJS", *export, source, expected=2,
            diagnostic=b"module and JavaScript binding paths must be distinct")

    # Without exports there are no bindings. The same paths are available for a receipt.
    output = work / "module.wasm"
    run("build", "-t", "wasm32", "-o", output, "--receipt", linked / "module.d.mts", source)
    receipt = json.loads((work / "module.d.mts").read_bytes())
    if receipt["artifact_sha256"] != hashlib.sha256(output.read_bytes()).hexdigest():
        raise RuntimeError("unexpected receipt for a module without exports")
    output.unlink()
    return source


def check_receipts(run, source, work, linked):
    message = b"artifact and receipt paths must be distinct"
    bundle = work / "site"
    for name in ("site", "site/app.wasm", "site/index.html", "site/qq_web.js"):
        run("build", "-t", "web", "--verify-output", "-o", f"{bundle}///",
            "--receipt", linked / name, source, expected=2, diagnostic=message)
        if bundle.exists() and list(bundle.iterdir()):
            raise RuntimeError("conflicting receipt published a partial bundle")

    # A new bundle can create the receipt's own parent.
    site = work / "new-site"
    report = linked / site.name / "report.json"
    run("build", "-t", "web", "-o", f"{site}///", "--receipt", report, source)
    run("build", "-t", "web", "-o", f"{linked / site.name}{os.sep * 3}", "--receipt", report, source)
    digest = hashlib.sha256((site / "app.wasm").read_bytes()).hexdigest()
    if json.loads(report.read_bytes())["artifact_sha256"] != digest:
        raise RuntimeError("receipt does not describe the new bundle")

    for target, artifact, conflict, flags in (
        ("wasm32", "module.wasm", "module.d.mts", ["--export", "inc"]),
        ("dll", "api.c", "api.h", [f"--emit-header={work / 'api.h'}"]),
    ):
        sentinel = work / conflict
        sentinel.write_bytes(b"prior output")
        run("build", "-t", target, "-o", work / artifact, *flags, "--receipt", linked / conflict,
            source, expected=2, diagnostic=message)
        if (work / artifact).exists() or sentinel.read_bytes() != b"prior output":
            raise RuntimeError(f"conflicting receipt changed outputs for {target}")


def check_web_directory(run, source, work):
    if os.name != "posix":
        return
    real = work / "bundle"
    real.mkdir()
    link = work / "bundle-link"
    link.symlink_to(real, target_is_directory=True)
    module = real / "app.wasm"
    module.write_bytes(b"previous bundle")
    report = work / "bundle.json"
    for suffix in ("", "/", "//", "/.//./"):
        run("build", "-t", "web", "-o", f"{link}{suffix}", "--receipt", report, source,
            expected=1, diagnostic=b"not a directory")
        if report.exists() or list(real.iterdir()) != [module] or module.read_bytes() != b"previous bundle":
            raise RuntimeError("rejected web output changed the destination or receipt")

    # A backslash can be the last byte of a POSIX directory name.
    site = work / "bundle\\"
    run("build", "-t", "web", "-o", f"{site}///", source)
    if not (site / "app.wasm").is_file() or module.read_bytes() != b"previous bundle":
        raise RuntimeError("web output used a different directory")


def check_incomplete(run, source, work):
    report = work / "report.json"
    report.write_bytes(b"earlier report")
    for target, name in (("wasm32", "app.mjs"), ("web", "index.html")):
        folder = work / target
        (folder / name).mkdir(parents=True)
        module = folder / "app.wasm"
        module.write_bytes(b"earlier module")
        output = folder if target == "web" else module
        for path in (report, "-"):
            run("build", "-t", target, "-o", output, "--export", "inc", "--receipt", path, source,
                expected=1, diagnostic=b"not a regular file")
        if module.read_bytes() != b"earlier module" or report.read_bytes() != b"earlier report":
            raise RuntimeError("a generated file could not be written but the module or receipt changed")

    output = work / "main.c"
    run("build", "-t", "c11", "-o", output, "--receipt", work, source,
        expected=1, diagnostic=b"not a regular file")
    missing = work / "missing"
    for target, flags in (
        ("c11", ["--receipt", missing / "report.json"]),
        ("dll", ["--header", missing / "api.h"]),
        ("dll", [f"--emit-def={missing / 'api.def'}"]),
    ):
        run("build", "-t", target, "-o", output, *flags, source, expected=1, diagnostic=b"invalid output path")
    if output.exists() or output.with_suffix(".def").exists():
        raise RuntimeError("invalid secondary destination still created an artifact")

    site = work / "incomplete-site"
    run("build", "-t", "web", "-o", site, "--receipt", missing / "report.json", source,
        expected=1, diagnostic=b"invalid output path")
    if site.exists() and list(site.iterdir()):
        raise RuntimeError("missing receipt directory left a partial bundle")

    run("build", "-t", "unknown", "--receipt", work, source, expected=2, diagnostic=b"unsupported target")
    run("build", "-t", "dll", "--header", "", source, expected=2, diagnostic=b"missing value for --header")


def check_sources(run, work, linked):
    package = work / "sources"
    package.mkdir()
    entry = package / "main.qq"
    peer = package / "helper.qq"
    entry.write_text("import helper\nmain() int: helper.answer()\n", encoding="utf-8")
    peer.write_text("answer() int: 0\n", encoding="utf-8")
    other = linked / package.name
    output = package / "app"
    snapshot = {p.name: p.read_bytes() for p in package.iterdir()}
    message = b"output would replace a source file"
    for args in (("-o", other / peer.name), ("-o", output, "--receipt", other / entry.name),
                 ("-t", "dll", "-o", output.with_suffix(".c"), "--header", other / peer.name)):
        run("build", "--release", *args, entry, expected=2, diagnostic=message)
        if {p.name: p.read_bytes() for p in package.iterdir()} != snapshot:
            raise RuntimeError(f"build changed inputs or created partial output for {args}")

    if os.name == "posix":
        sub = package / "project" / "sub"
        sub.mkdir(parents=True)
        link = package / "link"
        link.symlink_to(sub, target_is_directory=True)
        target = sub.parent / entry.name
        target.write_bytes(b"main() {}\n")
        for dest in (entry, target):
            run("build", "-t", "c11", "-o", dest, link / ".." / entry.name, expected=2, diagnostic=message)
        if entry.read_bytes() != snapshot[entry.name] or target.read_bytes() != b"main() {}\n":
            raise RuntimeError("build wrote through a directory alias followed by ..")

    # Creating the output directory can make a previously missing receipt path resolve.
    bundle = package / "site"
    run("build", "-t", "web", "-o", bundle, "--receipt", bundle / ".." / peer.name,
        entry, expected=2, diagnostic=message)
    if peer.read_bytes() != snapshot[peer.name] or bundle.exists() and any(bundle.iterdir()):
        raise RuntimeError("first web build wrote files before checking the resolved receipt")

    # Roots can have any extension, including a generated binding or a bundle page.
    for target, name in (("wasm32", "app.mjs"), ("web", "index.html")):
        site = package / target
        site.mkdir()
        src = site / name
        data = b"inc(x word) word: x+1\nmain() {}\n"
        src.write_bytes(data)
        dest = other / target
        run("build", "-t", target, "--export", "inc", "-o", dest if target == "web" else dest / "app.wasm",
            src, expected=2, diagnostic=message)
        if list(site.iterdir()) != [src] or src.read_bytes() != data:
            raise RuntimeError(f"generated files changed the input for {target}")


def check_outputs(compiler, root):
    real = root / "real tmp"
    work = real / "nested"
    work.mkdir(parents=True)
    linked = work
    if os.name == "posix":
        linked = root / "linked tmp"
        linked.symlink_to(work, target_is_directory=True)
    source = root / "main.qq"
    source.write_text("main() int: 0\n", encoding="utf-8")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), TMPDIR=str(linked))

    def run(*args, expected=0, diagnostic=b""):
        cmd = [str(compiler), *map(str, args)]
        result = subprocess.run(cmd, cwd=root, env=settings, umask=0o022, capture_output=True, timeout=60)
        if expected and result.stdout:
            raise RuntimeError(f"{cmd}: unexpected output on failure {result.stdout!r}")
        if result.returncode != expected or diagnostic not in result.stderr:
            raise RuntimeError(f"{cmd}: exit {result.returncode}, expected {expected}\n{result.stderr!r}")

    def build(path, *, expected=0):
        run("build", "-t", "c11", "-o", path, source, expected=expected)

    check_sources(run, work, linked)
    exports = check_bindings(run, root, work, linked)
    check_receipts(run, exports, work, linked)
    check_web_directory(run, exports, work)
    check_incomplete(run, exports, work)
    if os.name != "posix":
        return
    baseline = work / "baseline.c"
    build(baseline)
    payload = baseline.read_bytes()
    if not payload:
        raise RuntimeError("compiler produced an empty C output")

    target = work / "output.c"
    build(linked / target.name)
    if target.read_bytes() != payload or stat.S_IMODE(target.stat().st_mode) != 0o644:
        raise RuntimeError("new output changed bytes or mode through the linked parent")
    build(linked / target.name)
    if target.read_bytes() != payload or stat.S_IMODE(target.stat().st_mode) != 0o600:
        raise RuntimeError("replacement changed bytes or private mode through the linked parent")

    build(linked / ".." / "parent.c")
    if (real / "parent.c").read_bytes() != payload or (root / "parent.c").exists():
        raise RuntimeError("dot-dot was resolved before following the parent link")

    sentinel = root / "preserve"
    sentinel.write_bytes(b"leave this file unchanged")
    leaf = work / "leaf.c"
    leaf.symlink_to(sentinel)
    build(linked / leaf.name)
    if leaf.is_symlink() or leaf.read_bytes() != payload or sentinel.read_bytes() != b"leave this file unchanged":
        raise RuntimeError("atomic output followed the final symlink")

    build(linked / "missing" / "output.c", expected=1)
    build(f"{linked}/trailing/", expected=1)
    if (work / "missing").exists() or (work / "trailing").exists():
        raise RuntimeError("an invalid destination created output")

    report = work / "api.html"
    run("doc", "--html", "--no-deps", "--no-std", "-o", linked / report.name, source)
    if b"<html" not in report.read_bytes():
        raise RuntimeError("HTML report was not published through the linked parent")

    target = NATIVE.get((platform.system(), platform.machine()))
    if target:
        check_executable(run, source, work, linked, target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-cli-output-") as tmp:
        check_outputs(args.qq.resolve(), Path(tmp).resolve())
    print("PASS CLI output keeps receipts, modules and generated files distinct")
    if os.name == "posix":
        print("PASS CLI output preserves destinations and modes through linked parents")


if __name__ == "__main__":
    main()
