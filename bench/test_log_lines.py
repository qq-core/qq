#!/usr/bin/env python3
"""Check concurrent log records and progress on independent Linux pipes."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile

from direct_host import build_verified, direct_runner, require_output
from direct_linux import TARGETS
from verify_receipts import unique_fields

CI_SUITE = "sh"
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
        obj = json.loads(line.decode("utf-8"), object_pairs_hook=unique_fields)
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
        line, end, extra = data.partition(b"\n")
        if end:
            if extra:
                raise AssertionError("Extra data after a short log line")
            record(line, expected)
            return
    raise AssertionError("Missing or incomplete short log line")


@contextmanager
def pipe():
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb", buffering=0) as data, os.fdopen(writer, "wb") as sink:
        yield data, sink


def check(command, warm, independent):
    import fcntl

    custom = warm > 0
    with pipe() as (data, sink), pipe() as (reply, progress):
        if fcntl.fcntl(sink, fcntl.F_SETPIPE_SZ, 4096) >= LENGTH:
            raise RuntimeError("The long write must exceed the pipe capacity")
        fd = sink.fileno() if custom else 2
        # With stderr and stdout both cached, use a fourth descriptor so the
        # short writer must pass a blocked writer on another uncached descriptor.
        short_fd = progress.fileno() if warm == 2 else 1
        other = short_fd if independent else fd
        args = [*command, str(fd), str(other), str(warm)]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                              pass_fds=tuple(n for n in {fd, other} if n > 2),
                              stderr=subprocess.PIPE if custom else sink) as child:
            sink.close()
            progress.close()
            try:
                # Keep the large write blocked while the other writer starts.
                first = chunk(data, 1)
                if first != b"{":
                    raise AssertionError("Missing start of the long log record")
                for stream in (child.stderr, child.stdout)[:warm]:
                    short_line(stream, "warm")
                child.stdin.write(b"!")
                if independent:
                    short_line(child.stdout if other == 1 else reply, "short")
                elif chunk(child.stdout, 1) != b"!":
                    raise AssertionError("Missing second writer")
                payload = bytearray(first)
                while part := chunk(data):
                    payload.extend(part)
                    if len(payload) > LENGTH + 512:
                        raise AssertionError("Excess log data")
                out, err = child.communicate(timeout=10)
                if chunk(reply, 1):
                    raise AssertionError("Extra output on the independent pipe")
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
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq_log_") as tmp:
        src = Path(tmp) / "writer.qq"
        src.write_text(PROGRAM, encoding="utf-8")
        for arch in ("native", *TARGETS):
            runner = () if arch == "native" else direct_runner(arch, ROOT)
            if runner is None:
                print(f"SKIP {arch} needs a Linux runner")
                continue
            exe = Path(tmp) / arch
            flags = ["--release", "--no-installed-sdk"]
            if arch == "native":
                subprocess.run([qq, "build", *flags, "-t", arch, "-o", exe, src],
                               check=True, cwd=tmp, env=settings, timeout=60)
            else:
                build_verified(qq, arch, src, exe, *flags, cwd=tmp, env=settings)
            # Use stderr, then a custom descriptor after writing to one or both standard streams.
            for warm in range(3):
                for independent in (False, True):
                    check([*runner, exe], warm, independent)
            print(f"PASS {arch} concurrent log records and independent descriptors")


if __name__ == "__main__":
    main()
