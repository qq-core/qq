#!/usr/bin/env python3
"""Check concurrent log records and progress on independent Linux pipes."""

import argparse
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile

from direct_host import build_verified, direct_runner, require_output
from direct_linux import TARGETS

ROOT = Path(__file__).resolve().parents[1]
LENGTH = 1024 * 1024
PROGRAM = r'''
import std/io
import std/log
import std/par
import std/str

_long(fd int) uses alloc io sync:
 use msg=str.repeat("x",1024*1024)
 if fd==2: return log.info(msg.as_str())
 event=log.event("info",msg.as_str())
 event.emit_fd(fd)

main() int uses alloc io mem sync:
 fd=str.parse_u64(arg(1))? as int
 other=str.parse_u64(arg(2))? as int
 warm=str.parse_u64(arg(3))?
 for i in 0..warm:
  prime=log.event("info","warm")
  prime.emit_fd(2-(i as int))
 if warm==2:
  // Fill every slot so the pipe writers must use the active list.
  files int[24]
  for i..files.len:
   files[i]=open_fd("/dev/null",1,0)
   assert(files[i]>=0)
   prime=log.event("info","warm")
   prime.emit_fd(files[i])
  for f in files: assert(close_fd(f as uint)==0)
 writer=par.go_void(_long,fd)?
 start byte[1]
 assert(io.read_stdin_bytes(start[..])? ==1)
 if other==fd: assert(io.write_all_fd(1,"!"))
 event=log.event("info","short")
 if other==2:
  sink=log.stderr_sink()
  assert(event.emit_to(&sink))
 else: event.emit_fd(other)
 writer.join()
 0
'''


def record(line, expected):
    try:
        obj = json.loads(line)
    except ValueError as exc:
        raise AssertionError(f"Invalid log record of {len(line)} bytes") from exc
    if (type(obj) is not dict or type(obj.get("ts")) is not int or
            obj != {"ts": obj["ts"], "lvl": "info", "msg": expected}):
        raise AssertionError(f"Wrong log record of {len(line)} bytes")


def chunk(stream, limit=65536):
    if not select.select([stream], [], [], 10)[0]:
        raise TimeoutError("Log writer made no progress")
    return stream.read(limit)


def short_line(stream, expected):
    data = bytearray()
    while len(data) < 256:
        part = chunk(stream, 256 - len(data))
        if not part:
            break
        data.extend(part)
        if data.endswith(b"\n"):
            record(data, expected)
            return
    raise AssertionError("Missing or incomplete short log line")


def check(exe, warm, independent):
    import fcntl

    custom = warm > 0
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb", buffering=0) as data, os.fdopen(writer, "wb") as sink:
        if fcntl.fcntl(writer, fcntl.F_SETPIPE_SZ, 4096) >= LENGTH:
            raise RuntimeError("The long write must exceed the pipe capacity")
        fd = writer if custom else 2
        args = [exe, str(fd), str(1 if independent else fd), str(warm)]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                              pass_fds=(fd,) if custom else (),
                              stderr=subprocess.PIPE if custom else sink) as child:
            sink.close()
            try:
                # Keep the large write blocked while the other writer starts.
                first = chunk(data, 1)
                if first != b"{":
                    raise AssertionError("Missing start of the long log record")
                for stream in (child.stderr, child.stdout)[:warm]:
                    short_line(stream, "warm")
                child.stdin.write(b"!")
                if independent:
                    short_line(child.stdout, "short")
                elif chunk(child.stdout, 1) != b"!":
                    raise AssertionError("Missing second writer")
                payload = bytearray(first)
                while part := chunk(data):
                    payload.extend(part)
                    if len(payload) > LENGTH + 512:
                        raise AssertionError("Excess log data")
                out, err = child.communicate(timeout=10)
            except BaseException:
                child.kill()
                child.wait()
                raise
    require_output(str(args), child.returncode, out, err or b"")
    parts = payload.split(b"\n")
    if len(parts) != (2 if independent else 3) or parts[-1]:
        raise AssertionError(f"Wrong line endings for {args}")
    record(parts[0], "x" * LENGTH)
    if not independent:
        record(parts[1], "short")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP log pipes require Linux")
        return
    targets = ["native", *(t for t in TARGETS if direct_runner(t, ROOT) == ())]
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq_log_") as tmp:
        src = Path(tmp) / "writer.qq"
        src.write_text(PROGRAM, encoding="utf-8")
        for arch in targets:
            exe = Path(tmp) / arch
            flags = ["--release", "--no-installed-sdk"]
            if arch == "native":
                subprocess.run([qq, "build", *flags, "-t", arch, "-o", exe, src],
                               check=True, cwd=tmp, env=settings, timeout=60)
            else:
                build_verified(qq, arch, src, exe, *flags, cwd=tmp, env=settings)
            # Use stderr, then a custom descriptor after writing to one or both standard streams.
            for warm in range(3):
                check(exe, warm, False)
                if warm < 2:
                    check(exe, warm, True)
            print(f"PASS {arch} concurrent log records and independent descriptors")


if __name__ == "__main__":
    main()
