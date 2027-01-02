#!/usr/bin/env python3
"""Exercise closed output pipes and reset TCP peers through standalone programs and CLI interpreters."""

import argparse
import os
from pathlib import Path
import platform
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time

from direct_host import build_verified, canonical_target, direct_runner, require_output, source_facts

ROOT = Path(__file__).resolve().parents[1]
HOST = {"x86_64": "x86_64-linux", "aarch64": "aarch64-linux", "riscv64": "riscv64-linux"}.get(platform.machine())
PROGRAM = r'''
main() int uses io net:
 if arg(1)=="pipe":
  for i..3: _=io.write_stdout_bytes("ping") !write: return 23
  return 0
 if arg(1)=="file":
  fd=str.parse_u64(arg(2)) !badint: return 41
  for i..3:
   if trust { write_fd(fd,"ping".ptr,4) }!=4: return 23
  return 0
 if arg(1)=="short":
  s=arg(2)
  n=io.write_stdout_bytes(s) !write: return 23
  return if n==s.len/2: 37 else: 38
 if arg(1)=="puts" { puts("ping"); return 7 }
 p=str.parse_u64(arg(1)) !badint: return 41
 c=net.connect("127.0.0.1",p) !net: return 42
 // Wait until connect finishes before the harness resets the peer.
 _=c.write_some("!") !net: return 44
 local=tcp_local_port(c.fd)
 if local<=0: return 45
 print_u(local as uint)
 io.flush()
 // Consume the reset so the next writes reach EPIPE.
 buf byte[1]; _=c.read_into(buf[..]) !net: 0
 _=c.write_some("x") !net: 0
 _=c.write_some("x") !net: return 24
 43
'''


CHILD = r'''
main() int uses io alloc:
 a=["/bin/sh","-c","kill -PIPE $$ && exit 42"]
 _=io.write_stdout_bytes("ping") !write: return 23
 if arg(1)=="exec":
  rc=os.exec(a)
  return if rc<0||rc==141: 15 else: rc
 out=os.capture(a) !_ { return 41 }
 if out.code==-13: 15 else: out.code
'''


def child_port(child, cmd):
    deadline = time.monotonic() + 10
    line = b""
    while len(line) < 6 and not line.endswith(b"\n"):
        ready, _, _ = select.select([child.stdout], [], [], max(0, deadline - time.monotonic()))
        if not ready:
            break
        char = os.read(child.stdout.fileno(), 1)
        if not char:
            break
        line += char
    port = int(line) if line.endswith(b"\n") and line[:-1].isdigit() else 0
    if not 0 < port <= 65535:
        raise AssertionError((cmd, "invalid child TCP port", line, child.poll()))
    return port


def reset_child_peer(listener, port, cmd):
    deadline = time.monotonic() + 10
    while (remaining := deadline - time.monotonic()) > 0:
        listener.settimeout(remaining)
        peer, address = listener.accept()
        with peer:
            if address[1] != port:
                continue
            peer.settimeout(10)
            data = peer.recv(1)
            if data != b"!":
                raise AssertionError((cmd, address, data))
            peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        return
    raise AssertionError((cmd, "missing child peer", port))


def check(cmd):
    good = subprocess.run([*cmd, "pipe"], capture_output=True, timeout=10)
    require_output(cmd, good.returncode, good.stdout, good.stderr, b"ping" * 3)
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as closed:
        for arg, status in (("pipe", 23), ("puts", 7)):
            r = subprocess.run([*cmd, arg], stdout=closed, stderr=subprocess.PIPE, timeout=10)
            if r.returncode != status or r.stderr:
                raise AssertionError(r)
    if platform.system() == "Linux":
        import fcntl
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as src, os.fdopen(writer, "wb") as dst:
            cap = fcntl.fcntl(writer, fcntl.F_SETPIPE_SZ, 4096)
            os.set_blocking(writer, False)
            r = subprocess.run([*cmd, "short", "a" * (2 * cap)], stdout=dst, stderr=subprocess.PIPE, timeout=10)
            dst.close()
            require_output(cmd, r.returncode, src.read(), r.stderr, b"a" * cap, expected_status=37)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with subprocess.Popen([*cmd, str(listener.getsockname()[1])], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as child:
            try:
                reset_child_peer(listener, child_port(child, cmd), cmd)
                out, err = child.communicate(timeout=10)
                require_output(cmd, child.returncode, out, err, expected_status=24)
            finally:
                if child.poll() is None:
                    child.kill()


def check_launch(cmd, inherited=True):
    for mode in ("exec", "capture"):
        for reset in ([True, False] if inherited else [True]):
            r = subprocess.run([*cmd, mode], capture_output=True, restore_signals=reset, timeout=10)
            require_output((cmd, mode, reset), r.returncode, r.stdout, r.stderr, b"ping",
                           expected_status=15 if reset else 42)


def check_diagnostic(cmd, trap):
    # A failed diagnostic must preserve the trap or propagated write error.
    rd, wr = os.pipe()
    os.close(rd)
    with os.fdopen(wr, "wb") as closed:
        r = subprocess.run(cmd, stdout=closed, stderr=subprocess.PIPE, timeout=10)
        if r.returncode != 1 or (b"trap" if trap else b"write") not in r.stderr:
            raise AssertionError(r)
        broken = subprocess.run(cmd, stdout=closed, stderr=closed, timeout=10)
        if broken.returncode != r.returncode:
            raise AssertionError((cmd, r, broken))


def check_pipe_write(compiler, src):
    # Keep network code live. A pipe write must still avoid a failed socket call.
    c, exe = src.with_suffix(".c"), src.with_suffix(".probe")
    c.unlink(missing_ok=True)
    exe.unlink(missing_ok=True)
    subprocess.run([compiler.resolve(), "build", "--release", "-t", "c11", src, "-o", c], check=True, timeout=60)
    with c.open("a") as f:
        f.write("\nssize_t __wrap_send(int fd, const void *p, size_t n, int flags) { _Exit(91); }\n")
    subprocess.run(["cc", "-std=c11", "-Wl,--wrap=send", c, "-lm", "-o", exe], check=True, timeout=30)
    r = subprocess.run([exe, "pipe"], capture_output=True, timeout=10)
    require_output(compiler, r.returncode, r.stdout, r.stderr, b"ping" * 3)
    with tempfile.TemporaryFile() as f:
        fd = f.fileno()
        r = subprocess.run([exe, "file", str(fd)], pass_fds=(fd,), capture_output=True, timeout=10)
        require_output(compiler, r.returncode, r.stdout, r.stderr)
        f.seek(0)
        data = f.read()
        if data != b"ping" * 3:
            raise AssertionError((compiler, data))


def check_library(compiler, tmp):
    # A library can launch a child and export a name used by executable startup.
    src = tmp / "library.qq"
    lib = tmp / "qq_pipe.so"
    src.write_text('qq_pipe(x uint) uint: x\nlaunch() int uses alloc io: os.exec(["/bin/true"])\n'
                   'attempt(fd uint) int uses io: trust { write_fd(fd,"!".ptr,1) }\n')
    subprocess.run([compiler.resolve(), "build", "--release", "-t", "so", src, "-o", lib], check=True, timeout=60)
    script = """
import ctypes, errno, signal, socket, sys
seen = []
signal.signal(signal.SIGPIPE, lambda sig, frame: seen.append(sig))
lib = ctypes.CDLL(sys.argv[1], use_errno=True)
lib.attempt.argtypes = [ctypes.c_uint64]
lib.attempt.restype = ctypes.c_int64

def check_handler():
    signal.raise_signal(signal.SIGPIPE)
    if seen != [signal.SIGPIPE]:
        raise AssertionError(("SIGPIPE handler", seen))
    seen.clear()

def check_write(fd):
    ctypes.set_errno(0)
    result = lib.attempt(fd)
    error = ctypes.get_errno()
    if result != -1 or error != errno.EPIPE or seen:
        raise AssertionError(("closed socket", result, error, seen))

check_handler()
if lib.qq_pipe(37) != 37:
    raise AssertionError("wrong library result")
writer, reader = socket.socketpair()
reader.close()
with writer:
    check_write(writer.fileno())
    check_handler()
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    check_write(writer.fileno())
"""
    subprocess.run([sys.executable, "-c", script, lib], check=True, timeout=10)


def check_case(name, cmd, *, inherited=True):
    if name == "pipe":
        check(cmd)
    elif name == "launch":
        check_launch(cmd, inherited)
    else:
        check_diagnostic(cmd, name == "trap")


def check_targets(compiler, targets, src):
    out = src.with_suffix(".bin")
    reference = None
    for target in map(canonical_target, targets):
        out.unlink(missing_ok=True)
        if target == "native":
            runner = ()
            subprocess.run([compiler, "build", "-t", target, "--release", src, "-o", out], check=True, timeout=60)
        else:
            runner = direct_runner(target, ROOT)
            if runner is None:
                raise RuntimeError(f"no runner for {target}")
            proof = build_verified(compiler, target, src, out, "--release")
            reference = source_facts(proof, reference, src, target)
        check_case(src.stem, [*runner, out])
        print(f"PASS {compiler.name} {target} {src.stem}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    ap.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    ap.add_argument("--targets", default=f"native,{HOST}" if platform.system() == "Linux" and HOST else "native")
    args = ap.parse_args()
    if os.name != "posix":
        print("SIGPIPE requires a POSIX host")
        return
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory() as tmp:
        if platform.system() == "Linux":
            check_library(args.qq, Path(tmp))
        for name, text in (("pipe", PROGRAM), ("launch", CHILD), ("trap", "main() uses io: assert(false)\n"),
                           ("propagate", '!main() uses io: _=io.write_stdout_bytes("hi")?\n')):
            src = Path(tmp) / (name + ".qq")
            src.write_text(text)
            for compiler, targets in ((args.qqc, ["native"]), (args.qq, args.targets.split(","))):
                if name == "pipe" and platform.system() == "Linux":
                    check_pipe_write(compiler, src)
                interp = [compiler.resolve(), "run", "-t", "interp", src, "--"]
                # Rust Command sets SIGPIPE to default in the child unconditionally.
                check_case(name, interp, inherited=compiler != args.qqc)
                check_targets(compiler.resolve(), targets, src)


if __name__ == "__main__":
    main()
