"""Verify Windows capture artifacts and execute the existing stream oracle."""
from pathlib import Path
import shutil
import sys

from direct_host import verified_artifact

TARGET = "x86_64-windows"


def check_capture(qq: Path, fixture: Path, tmp: Path, settings, run) -> int:
    src = tmp / "capture fixture.qq"
    shutil.copyfile(fixture, src)
    for profile, flags in (("dev", ()), ("release", ("--release",))):
        label = f"Windows capture {profile}"
        exe = tmp / f"capture fixture {profile}.exe"
        plain = tmp / f"capture fixture {profile} plain.exe"
        build = [str(qq), "build", "-t", TARGET, "--strict-borrows", *flags, str(src)]
        try:
            result = run([*build, "--verify-output", "--receipt", "-", "-o", str(exe)], cwd=tmp, env=settings)
            if result.returncode:
                raise ValueError(f"verified build exited {result.returncode}\n{result.stdout}\n{result.stderr}")
            verified_artifact(result.stdout, exe, TARGET, bool(flags))
            result = run([*build, "-o", str(plain)], cwd=tmp, env=settings)
            if result.returncode:
                raise ValueError(f"ordinary build exited {result.returncode}\n{result.stdout}\n{result.stderr}")
            if exe.read_bytes() != plain.read_bytes():
                raise ValueError("--verify-output changed the PE image")
            result = run([str(exe), "parent", str(exe)], cwd=tmp, env=settings, timeout=30.0)
            actual = result.returncode, result.stdout, result.stderr
            expected = 0, "capture argc and streams agree\n", ""
            if actual != expected:
                raise ValueError(f"expected {expected!r}, got {actual!r}")
        except (OSError, ValueError) as exc:
            print(f"FAIL {label} {exc}", file=sys.stderr)
            return 1
        print(f"  PASS  {label} receipt, ordinary PE, arguments, streams and exit code")
    return 0
