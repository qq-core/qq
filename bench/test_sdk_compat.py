#!/usr/bin/env python3
"""Check frozen callers of Stable SDK APIs with both compilers."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from scfg_cutover_report import check_report, function_coverage

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "bench/fixtures/sdk_compat"


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def run(binary, cwd, settings, *args, status=0):
    command = [str(binary), *map(str, args)]
    result = subprocess.run(command, cwd=cwd, env=settings, capture_output=True, timeout=120)
    if result.returncode != status or result.stderr:
        raise AssertionError((command, result.returncode, result.stdout, result.stderr))
    return result.stdout


def check(binary, cwd, settings, source, *, status=0):
    output = run(
        binary, cwd, settings, "check", "--library", "--safety-cfg-cutover", "--json", source, status=status,
    )
    data = json.loads(output)
    diagnostics = check_report(data, status, require_solver_work=True)
    marker = data["safety_cfg_cutover"]
    coverage = function_coverage(marker, source, cwd)
    require(marker["frontend_ok"] and coverage[source.resolve()][2] > 0, (binary, source, coverage))
    if status == 0:
        require(not diagnostics, (binary, source, diagnostics))
    return diagnostics, coverage


def check_sdk(compilers, work, settings):
    """A borrowing caller keeps its first view across a second lookup and moves the tail."""
    source = work / "metric_queue.qq"
    for compiler in compilers:
        _, coverage = check(compiler, work, settings, source)
        std = Path(settings["QQ_STD"])
        sdk_modules = {(std / name).resolve() for name in ("str.qq", "vec.qq")}
        require(sdk_modules <= coverage.keys() and coverage[source] == (2, 0, 2), (compiler, coverage))
    result = run(
        compilers[1], work, settings, "test", "-t", "interp", "--strict-borrows", "--json", source,
    )
    report = json.loads(result)
    require(report["total"] == report["passed"] == 1, report)


def signatures(binary, provider, settings):
    output = run(binary, provider.parent, settings, "sigs", "--no-deps", "--pub", "--json", provider.name)
    api = json.loads(output)
    module, = api["modules"]
    declaration, = module["fns"]
    require(declaration["name"] == "pick", (binary, api))
    return api


def check_library(compilers, work, settings):
    """Changing only a returned borrow can break a frozen downstream source."""
    client = work / "client"
    main = client / "src/main.qq"
    provider = work / "select_view/src/lib.qq"
    # Keep the lock, then discard the snapshot so checks must read the live provider.
    with tempfile.TemporaryDirectory(prefix="sync-cache-", dir=work) as cache:
        sync_settings = dict(settings, QQ_CACHE=cache)
        synced = json.loads(run(compilers[1], client, sync_settings, "sync", "--json"))
    require(synced["ok"] and synced["n"] == 1, synced)
    lock = client / "qq.lock"
    original_lock = lock.read_bytes()
    original = provider.read_text(encoding="utf-8")
    original_apis = {}
    for binary in compilers:
        _, coverage = check(binary, client, settings, main)
        require(coverage[provider][2] == 1, (binary, coverage))
        run(binary, client, settings, "run", "-t", "interp", main)
        original_apis[binary] = signatures(binary, provider, settings)

    # The public declaration stays byte-for-byte identical through the colon.
    header, separator, body = original.partition(":")
    require(separator and body.strip() == "primary", original)
    provider.write_text(f"{header}: alternate\n", encoding="utf-8")
    for binary in compilers:
        require(signatures(binary, provider, settings) == original_apis[binary], binary)
        diagnostics, coverage = check(binary, client, settings, main, status=1)
        require(coverage[provider][2] == 1, (binary, coverage))
        row, = diagnostics
        require(row["code"] == "E130" and (client / row["file"]).resolve() == main, row)
        require(row["line"] == 11 and row["mutation"]["line"] == 10, row)
    require(lock.read_bytes() == original_lock, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    compilers = args.qqc.resolve(), args.qq.resolve()
    if any(not path.is_file() or not os.access(path, os.X_OK) for path in compilers):
        parser.error("--qqc and --qq must point to executable compilers")
    if compilers[0].samefile(compilers[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    with tempfile.TemporaryDirectory(prefix="qq-sdk-compat-") as tmp:
        work = Path(tmp).resolve()
        settings = dict(
            os.environ, HOME=str(work), USERPROFILE=str(work), QQ_STD=str(args.std.resolve()),
            QQ_CACHE=str(work / "cache"), QQ_NO_CACHE="1",
        )
        shutil.copytree(FIXTURES, work, dirs_exist_ok=True)
        check_sdk(compilers, work, settings)
        check_library(compilers, work, settings)
    print("Stable SDK callers and unchanged-signature borrow regression checked on both compilers")


if __name__ == "__main__":
    main()
