#!/usr/bin/env python3
"""Exercise verified Node Wasm writes on ordinary and capacity-limited descriptors."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic

from direct_host import direct_runner
from verify_receipts import build_probe
from verify_wasm_node import build_launcher, node_command, verify_image


ROOT = Path(__file__).resolve().parents[1]
SOURCE = r"""
import std/io
import std/os
import std/str

// A valid low word must not stand in for a process argument outside the Wasm32 range.
wide_arg(program str,index uint) int uses io:
 table uint[2]
 trust:
  table[0]=program.ptr as uint
  table[1]=program.len
  table[index]+=1<<32
  run_proc(&table[0],&table[1],1)

main() int uses io alloc:
 mode=arg(1)
 if mode=="args":
  program=arg(2)
  argv=[program,"-c","import sys\nsys.exit(19 if sys.argv[1:]==['','caf'+chr(233)] else 9)","","café"]
  if os.exec(argv[..])!=19: return 20
  use r=os.capture(argv[..]) !_: return 21
  if r.code!=19: return 22
  for i..2:
   if wide_arg(program,i)!=-1: return 23
  return 0
 if mode=="capture-pipe":
  fd int=if arg(2)=="2": 2 else: 1
  argv=[arg(3),"-c","__import__('sys').stdout.buffer.write(bytes(range(256))*256)"]
  use result=os.capture(argv[..],65536) !_: return 40
  if result.code!=0 || result.stdout.len!=65536 || result.stderr.len!=0: return 41
  if !io.write_all_fd(3-fd,"ready\n"): return 42
  return if io.write_all_fd(fd,result.stdout.as_str()): 37 else: 43
 if mode=="zero":
  n=trust { write_fd(1,"".ptr,0) }
  return if n==0: 0 else: 39
 if mode=="stderr":
  return if io.write_all_fd(2,"ping"): 0 else: 23
 if mode=="print":
  puts("ping")
  eputs("pong")
  return 7
 if mode=="trap": assert(false)
 if mode=="line-sizes":
  use line=str.buf_with_cap(4096)
  for _..4095: line.push_byte('x')
  puts(line.as_str())
  line.push_byte('y')
  puts(line.as_str())
  line.clear()
  line.push_byte(255)
  line.push_byte(0)
  eputs(line.as_str())
  puts(line.as_str())
  puts("")
  puts("end")
  return 0
 if mode=="short-line":
  puts(arg(2))
  eputs("ready")
  return 37
 if mode=="short":
  s=arg(2)
  n=io.write_stdout_bytes(s) !write: return 23
  more=io.write_stdout_bytes("!") !write: 0
  eputs("ready")
  return if n==s.len/2 && more==0: 37 else: 38
 if mode=="order":
  use line=str.buf_with_cap(128*1024)
  for _..8192: line.push("0123456789abcdef")
  puts(line.as_str())
  io.write_stdout("raw\0tail") !write: return 23
  print_u(42)
  print_i(-17)
  print_f(-0.0)
  eputs("before")
  if !io.write_all_fd(2,"middle\0"): return 24
  eputs("after")
  if os.exec([arg(2),"-c","__import__('os').write(1,b'child\\n')"])!=0: return 25
  puts("end")
  return 0
 io.write_stdout("ping") !write: return 23
 0
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def run(cmd, mode, *args, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
    return subprocess.run([*cmd, mode, *args], timeout=30,
                          stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)


def check_broken(cmd, sink):
    out = run(cmd, "stdout", stdout=sink)
    err = run(cmd, "stderr", stderr=sink)
    empty = run(cmd, "zero", stdout=sink)
    printed = run(cmd, "print", stdout=sink, stderr=sink)
    trapped = run(cmd, "trap", stdout=sink, stderr=sink)
    require((out.returncode, out.stderr) == (23, b""), out)
    require((err.returncode, err.stdout) == (23, b""), err)
    require((empty.returncode, empty.stderr) == (0, b""), empty)
    require(printed.returncode == 7, printed)
    require(trapped.returncode == 1, trapped)


def check_short(cmd, mode):
    import fcntl
    import select

    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as src, os.fdopen(writer, "wb") as dst:
        cap = fcntl.fcntl(writer, fcntl.F_SETPIPE_SZ, 4096)
        os.set_blocking(writer, False)
        with subprocess.Popen([*cmd, mode, "x" * (2 * cap)], stdin=subprocess.DEVNULL,
                              stdout=dst, stderr=subprocess.PIPE) as child:
            dst.close()
            try:
                readable, _, _ = select.select([child.stderr], [], [], 30)
                require(readable and child.stderr.readline() == b"ready\n", cmd)
                deadline = monotonic() + 30
                result = bytearray()
                while True:
                    readable, _, _ = select.select([src], [], [], max(0, deadline - monotonic()))
                    require(readable, cmd)
                    part = os.read(reader, cap)
                    if not part:
                        break
                    result.extend(part)
                    require(len(result) <= cap, len(result))
                require(result == b"x" * cap, result)
                require(child.wait(timeout=30) == 37, cmd)
                require(child.stderr.read() == b"", cmd)
            finally:
                if child.poll() is None:
                    child.kill()


def check_capture_pipe(cmd, fd):
    import fcntl
    import select
    import signal

    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as src, os.fdopen(writer, "wb") as dst:
        cap = fcntl.fcntl(writer, fcntl.F_SETPIPE_SZ, 4096)
        require(os.get_blocking(writer), "expected a blocking pipe writer")
        settings = {"stdout": dst, "stderr": subprocess.PIPE} if fd == 1 else {
            "stdout": subprocess.PIPE, "stderr": dst}
        with subprocess.Popen([*cmd, "capture-pipe", str(fd), sys.executable],
                              stdin=subprocess.DEVNULL, start_new_session=True, **settings) as child:
            try:
                control = child.stderr if fd == 1 else child.stdout
                require(select.select([control], [], [], 30)[0] and control.readline() == b"ready\n", fd)
                require(os.get_blocking(writer), f"capture changed inherited output descriptor {fd} to nonblocking")
                dst.close()
                # The full payload cannot finish while this pipe has no reader.
                require(select.select([src], [], [], 30)[0] and child.poll() is None, fd)
                deadline = monotonic() + 30
                result = bytearray()
                expected = bytes(range(256)) * 256
                while len(result) < len(expected):
                    require(select.select([src], [], [], max(0, deadline - monotonic()))[0], fd)
                    part = os.read(reader, cap)
                    require(part, (fd, len(result)))
                    result.extend(part)
                require(result == expected, (fd, len(result)))
                require(child.wait(timeout=30) == 37, fd)
                require(src.read() == b"" and control.read() == b"", fd)
            finally:
                if child.poll() is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass


def check_stdio(cmd, route):
    launched = run(cmd, "args", sys.executable)
    require((launched.returncode, launched.stdout, launched.stderr) == (0, b"", b""), launched)
    print(f"PASS {route} empty and UTF-8 arguments and 64-bit table words")

    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as closed:
        check_broken(cmd, closed)
    print(f"PASS {route} closed stdout and stderr")

    ordered = run(cmd, "order", sys.executable)
    expected = b"0123456789abcdef" * 8192 + b"\nraw\0tail42\n-17\n-0\nchild\nend\n"
    require((ordered.returncode, ordered.stdout, ordered.stderr) == (0, expected, b"before\nmiddle\0after\n"),
            (ordered.returncode, len(ordered.stdout), ordered.stdout[-80:], ordered.stderr))
    print(f"PASS {route} exact line, raw, numeric and child output order")

    lines = run(cmd, "line-sizes")
    expected = b"x" * 4095 + b"\n" + b"x" * 4095 + b"y\n\xff\0\n\nend\n"
    require((lines.returncode, lines.stdout, lines.stderr) == (0, expected, b"\xff\0\n"), (
        lines.returncode, len(lines.stdout), lines.stdout[-32:], lines.stderr))
    print(f"PASS {route} exact byte lengths across large, short and empty lines")

    if sys.platform == "linux":
        for fd in (1, 2):
            check_capture_pipe(cmd, fd)
        print(f"PASS {route} capture preserves blocking stdout and stderr")
        with open("/dev/full", "wb") as full:
            check_broken(cmd, full)
        print(f"PASS {route} full output device")
        check_short(cmd, "short")
        check_short(cmd, "short-line")
        print(f"PASS {route} short raw and line writes on a full nonblocking pipe")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = ap.parse_args()
    qq = args.qq.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    settings = dict(os.environ, QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-verified-node-stdio-") as tmp:
        folder = Path(tmp).resolve()
        source = folder / "stdio.qq"
        source.write_text(SOURCE, encoding="utf-8")
        cli = [qq, "run", "-t", "wasm32", "--release", "--strict-borrows", source, "--"]
        check_stdio(cli, "CLI release")

        probe = build_probe(qq, ROOT, folder, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        launcher = build_launcher(qq, folder, settings)
        for profile, release in (("dev", False), ("release", True)):
            root = folder / profile
            root.mkdir()
            image = verify_image(qq, probe, source, root, settings, release)
            print(f"PASS {profile} receipt replay and ordinary image equality", flush=True)
            check_stdio(node_command(launcher, image, root, settings), f"verified {profile}")


if __name__ == "__main__":
    main()
