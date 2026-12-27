#!/usr/bin/env python3
"""Check Stage 0 child exit handling under inherited SIGCHLD dispositions."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = """import os, signal, sys
signal.signal(signal.SIGCHLD, int(sys.argv[1]))
os.execv(sys.argv[2], sys.argv[2:])
"""


def check(compiler, work):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(work),
                    QQ_CACHE=str(work / "cache"))
    for disposition in (signal.SIG_DFL, signal.SIG_IGN):
        def run(*args):
            return subprocess.run(
                [sys.executable, "-I", "-c", LAUNCHER, str(int(disposition)), str(compiler), *args],
                cwd=work, env=settings, capture_output=True, timeout=20,
            )

        invalid = run("verify", "--json", "--invalid-verify-flag")
        assert invalid.returncode == 2, (compiler, disposition, invalid)
        assert json.loads(invalid.stdout)["ok"] is False, invalid
        for program, status, field, value in (
            ("pass", 0, "runs", 1),
            ("raise SystemExit(31)", 1, "exit_code", 31),
            ("import os, signal\nos.kill(os.getpid(), signal.SIGTERM)", 1, "signal", signal.SIGTERM),
        ):
            result = run("bench", "--json", "--warmup", "0", "--runs", "1", "--",
                         sys.executable, "-I", "-c", program)
            assert result.returncode == status, (compiler, disposition, result)
            report = json.loads(result.stdout)
            assert report["ok"] is (status == 0) and report.get(field) == value, (
                compiler, disposition, result,
            )
    print(f"PASS {compiler.name} child statuses with default and ignored SIGCHLD")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    parser.add_argument("--stage0-qq", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "posix" or not hasattr(signal, "SIGCHLD"):
        print("SKIP SIGCHLD is unavailable")
        return
    with tempfile.TemporaryDirectory(prefix="qq_child_status_") as directory:
        package = Path(directory)
        qq = package / "bin/qq"
        qqc = package / "target/release/qqc"
        stage0_qq = qqc.with_name("qq")
        sdk = package / "std"
        sdk.mkdir()
        for name in ("_sdk.qq", "math.qq"):
            shutil.copy2(ROOT / "std" / name, sdk)
        for source, destination in ((args.qq, qq), (args.qqc, qqc), (args.stage0_qq, stage0_qq)):
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        check(qq, package)
        check(qqc, package)
        check(stage0_qq, package)


if __name__ == "__main__":
    main()
