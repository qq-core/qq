#!/usr/bin/env python3
"""Check that the Stage 0 interpreter retries interrupted file transfers."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROBE = """main() int uses io:
 trust:
  path="probe.data"
  fd=open_fd(path,1,0o600)
  if fd<0: return 10
  s="qq-retry"
  n=write_fd(fd as uint,s.ptr,s.len)
  if close_fd(fd as uint)!=0: return 11
  if n!=s.len as int: return 12
  fd=open_fd(path,0,0)
  if fd<0: return 13
  out byte[9]
  out[8]=173
  n=read_fd(fd as uint,out.ptr,out.len)
  if close_fd(fd as uint)!=0: return 14
  if n!=s.len as int: return 15
  for i..s.len:
   if out[i]!=s[i]: return 16
  if out[8]!=173: return 17
  0
"""

CASES = (
    ("control", "", "", 0, 0),
    ("read-interrupted", "read", "EINTR", 2, 0),
    ("write-interrupted", "write", "EINTR", 2, 0),
    ("read-error", "read", "EIO", 1, 15),
    ("write-error", "write", "EIO", 1, 12),
)


def check_case(tracer, command, work, scenario):
    name, op, error, count, expected_exit = scenario
    work = work / name
    work.mkdir()
    source, data, log = (work / name for name in ("probe.qq", "probe.data", "trace.log"))
    source.write_text(PROBE, encoding="ascii")
    trace = [tracer, "-f", "-qq", "-y", "-e", "trace=read,write", "-e", "signal=none",
             "-P", data, "-o", log]
    if count:
        when = "1" if count == 1 else f"1..{count}"
        trace += ["-e", f"inject={op}:error={error}:when={when}"]
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    result = subprocess.run([*trace, *command, source], cwd=work, env=settings,
                            capture_output=True, text=True, check=False, timeout=60)
    raw = log.read_text()
    if result.returncode != expected_exit or result.stdout or result.stderr:
        raise RuntimeError(f"{name}: expected exit {expected_exit}, got {result.returncode} "
                           f"with stdout={result.stdout!r}, stderr={result.stderr!r}\n{raw}")
    seen = []
    for line in raw.splitlines():
        call, status = line.split(maxsplit=1)[1].rsplit(" = ", 1)
        status = status.split()[1] if status.endswith(" (INJECTED)") else status
        seen.append((call.split("(", 1)[0], status))
    expected = []
    for call in ("write", "read"):
        if call == op:
            expected.extend([(call, error)] * count)
            if error == "EIO":
                break
        expected.append((call, "8"))
    if seen != expected:
        raise RuntimeError(f"{name}: expected transfers {expected!r}, got {seen!r}\n{raw}")
    if data.read_bytes() != (b"" if expected_exit == 12 else b"qq-retry"):
        raise RuntimeError(f"{name}: unexpected file contents")
    print(f"PASS {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", required=True, type=Path)
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        print("SKIP Linux file transfer interruption test")
        return
    tracer = shutil.which("strace")
    if tracer is None:
        parser.error("strace is required to inject file transfer errors")
    command = [args.qqc.resolve(), "run", "-t", "interp"]
    failures = []
    with tempfile.TemporaryDirectory(prefix="qq-interp-fd-eintr-") as tmp:
        for scenario in CASES:
            try:
                check_case(tracer, command, Path(tmp).resolve(), scenario)
            except RuntimeError as err:
                failures.append(str(err))
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
