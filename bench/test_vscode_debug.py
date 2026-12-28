"""Run the packaged extension against a real VS Code executable on Linux."""

import argparse
import contextlib
import json
import os
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "editors/vscode"
PROGRAM = """inner(text str,n uint) uint uses io:
 doubled=n*2
 result=doubled+5
 puts(text)
 result

main() uses io:
 print_u(inner("program",6))

test "reject selected":
 assert(false)

/// Select the declaration even when its documentation starts a line earlier.
test "selected":
 assert(inner("test",6)==17)

test "same ☃" {assert(false)}test "same ☃" {assert(inner("test",6)==17)}
test "before string": s="test "test "after string": assert(inner("test",6)==17)
"""


def run(opts, work):
    for name in (
        "extensions",
        "cache",
        "user/User",
        "project",
        "home",
        "config",
        "data",
        "tmp",
    ):
        (work / name).mkdir(mode=0o700, parents=True)
    (work / "project/program.qq").write_text(PROGRAM, encoding="utf-8")
    settings = {
        "qq.executablePath": str(opts.qq.resolve()),
        "telemetry.telemetryLevel": "off",
        "update.mode": "none",
        "extensions.autoUpdate": False,
        "workbench.startupEditor": "none",
        "debug.openDebug": "neverOpen",
        "debug.internalConsoleOptions": "neverOpen",
        "debug.focusWindowOnBreak": False,
    }
    (work / "user/User/settings.json").write_text(
        json.dumps(settings), encoding="utf-8"
    )
    with zipfile.ZipFile(opts.vsix) as archive:
        files = [path for path in archive.namelist() if path.startswith("extension/")]
        for name in ("qq_debug.py", "qq_lldb.py", "qq_gdb.py"):
            if f"extension/{name}" not in files:
                raise RuntimeError(f"VSIX is missing {name}")
        archive.extractall(work, files)
    child = dict(os.environ)
    for name, folder in {
        "HOME": "home",
        "TMPDIR": "tmp",
        "XDG_CONFIG_HOME": "config",
        "XDG_DATA_HOME": "data",
        "XDG_CACHE_HOME": "cache",
    }.items():
        child[name] = str(work / folder)
    child["QQ_STD"] = str(ROOT / "std")
    cmd = ["xvfb-run", "-a"] if opts.xvfb else []
    cmd.append(str(opts.code.resolve()))
    if os.getuid() == 0:
        cmd.append("--no-sandbox")
    cmd.extend(
        [
            "--disable-gpu",
            "--disable-telemetry",
            "--disable-updates",
            "--password-store=basic",
            "--skip-welcome",
            "--skip-release-notes",
            "--disable-workspace-trust",
            "--disable-extensions",
            f"--user-data-dir={work}/user",
            f"--extensions-dir={work}/extensions",
            f"--extensionDevelopmentPath={work}/extension",
            f"--extensionTestsPath={EXT}/debug.host.js",
            str(work / "project"),
        ]
    )
    with contextlib.ExitStack() as stack:
        # Keep Unix socket paths short even when TMPDIR is deeply nested.
        runtime = stack.enter_context(tempfile.TemporaryDirectory(prefix="qq-vscode-", dir="/tmp"))
        child["XDG_RUNTIME_DIR"] = runtime
        child["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/no-dbus"
        process = stack.enter_context(subprocess.Popen(cmd, start_new_session=True, env=child))
        try:
            status = process.wait(timeout=180)
            if status:
                raise RuntimeError(f"VS Code tests exited with status {status}")
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
    if any((work / "tmp").glob("qq_dap_*")):
        raise RuntimeError("Debug session files left behind")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--code", type=Path, required=True, help="Path to the VS Code executable"
    )
    parser.add_argument("--vsix", type=Path, default=EXT / "qq.vsix")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--xvfb", action="store_true")
    with tempfile.TemporaryDirectory() as td:
        run(parser.parse_args(), Path(td))
