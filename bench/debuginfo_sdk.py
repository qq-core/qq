"""Check DWARF paths for an SDK relative to the build directory."""

import os
import shutil
import subprocess
from pathlib import Path


def test_elf_relative_sdk(qq: str, td: Path, target: str, run):
    if not all(shutil.which(tool) for tool in ("addr2line", "nm")):
        return
    project = (td / "sdk-relative").resolve()
    local = project / "std/fs.qq"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("mark_local(n uint) uint: n+1\n")
    entry = project / "main.qq"
    entry.write_text('import "./std/fs" as local\nimport debug_sdk_bridge as bridge\n'
                     'main() uint uses io: local.mark_local(args_len())+bridge.mark(args_len())\n')
    build = project / "build"
    sdk = build / "vendor/sdk"
    sdk.mkdir(parents=True, exist_ok=True)
    (sdk / "fs.qq").write_text("mark_sdk(n uint) uint: n+2\n")
    (sdk / "debug_sdk_bridge.qq").write_text('import std/fs as sdk\nmark(n uint) uint: sdk.mark_sdk(n)\n')
    exe = build / target
    result = subprocess.run([qq, "build", "-t", target, "--profile", "-o", exe, entry], cwd=build,
                            env=os.environ | {"QQ_STD": "vendor/sdk"}, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    symbols = run(["nm", "-n", exe], cwd=project)
    if symbols.returncode != 0:
        raise AssertionError(symbols.stderr)
    pcs = {row[2]: row[0] for line in symbols.stdout.splitlines() if len(row := line.split()) == 3}
    found = run(["addr2line", "-e", exe, pcs["./std/fs.mark_local"], pcs["std/fs.mark_sdk"]], cwd=project)
    if found.returncode != 0:
        raise AssertionError(found.stderr)
    paths = [project / line.rsplit(":", 1)[0] for line in found.stdout.splitlines()]
    if [path.resolve() for path in paths] != [local, sdk / "fs.qq"]:
        raise AssertionError((target, found.stdout))
