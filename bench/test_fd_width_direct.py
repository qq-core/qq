#!/usr/bin/env python3
"""Run descriptor-width checks on verified Linux and WebAssembly images."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from direct_host import direct_runner
from direct_linux import ROOT, TARGETS, build_host_probe
from verify_receipts import replay_receipt
from verify_wasm_node import build_launcher, node_command

POSIX_FD_SRC = """import std/io
import std/log
import std/net

main() int uses io mem alloc sync net:
 tmp_path = "/tmp/qq_fd_width_direct_test.dat"
 if args_len() > 1: tmp_path = arg(1)
 wide_out = 0x1_0000_0001 as uint
 wide_zero = 0x1_0000_0000 as uint
 buf byte[8]
 st uint[3]

 // Safe stdlib wrappers must reject wide descriptors without writing to stdout.
 if io.write_all_fd(wide_out as int, "LEAK_IO\\n"): return 1
 ev = log.event("info", "LEAK_LOG")
 ev.emit_fd(wide_out as int)

 trust:
  // Zero-byte and non-zero calls on wide descriptors must fail without output.
  if write_fd(wide_out, "LEAK_RAW\\n".ptr, 9) != -1: return 2
  if write_fd(wide_out, "".ptr, 0) != -1: return 3
  if read_fd(wide_zero, &buf[0], 4) != -1: return 4
  if read_fd(wide_zero, &buf[0], 0) != -1: return 5
  if close_fd(wide_out) != -1: return 6

  // Open a regular file and verify all descriptor builtins reject 0x1_0000_0000 | fd.
  fd = open_fd(tmp_path, 1, 420)
  if fd < 0: return 7
  ufd = fd as uint
  wfd = 0x1_0000_0000 + ufd

  if write_fd(ufd, "abcdef".ptr, 6) != 6: return 8
  if write_fd(wfd, "ZZZZ".ptr, 4) != -1: return 9
  if write_fd(wfd, "".ptr, 0) != -1: return 10
  if pwrite_fd(wfd, "ZZZZ".ptr, 4, 0) != -1: return 11
  if pwrite_fd(wfd, "".ptr, 0, 0) != -1: return 12
  if pread_fd(wfd, &buf[0], 4, 0) != -1: return 13
  if pread_fd(wfd, &buf[0], 0, 0) != -1: return 14
  if truncate_fd(wfd, 2) != -1: return 15
  if file_size(wfd) != -1: return 16
  if file_sync(wfd, false) != -1: return 17
  if file_sync(wfd, true) != -1: return 18
  if seek_fd(wfd, 0, 0) != -1: return 19
  if file_stat(wfd, &st) != -1: return 20
  if fd_set_nonblock(wfd as int, true) != -1: return 21
  if close_fd(wfd) != -1: return 22

  // Valid descriptor operations must still succeed after rejected wide calls.
  if file_size(ufd) != 6: return 23
  if file_sync(ufd, false) != 0: return 24
  if seek_fd(ufd, 0, 0) != 0: return 25
  if file_stat(ufd, &st) != 0 || st[0] != 6: return 26
  if close_fd(ufd) != 0: return 27

  rfd = open_fd(tmp_path, 0, 0)
  if rfd < 0: return 28
  rufd = rfd as uint
  rwfd = 0x1_0000_0000 + rufd
  if read_fd(rwfd, &buf[0], 4) != -1: return 29
  if pread_fd(rufd, &buf[0], 6, 0) != 6: return 30
  if buf[0] != 'a' || buf[5] != 'f': return 31
  if read_fd(rufd, &buf[0], 6) != 6: return 32
  if buf[0] != 'a' || buf[5] != 'f': return 33
  if close_fd(rufd) != 0: return 34

  // TCP listener descriptor checks: tcp_local_port, tcp_accept, fd_set_nonblock, poll_fds.
  lfd = tcp_listen("127.0.0.1", 0)
  if lfd < 0: return 35
  lufd = lfd as uint
  lwfd = 0x1_0000_0000 + lufd
  port = tcp_local_port(lfd)
  if port <= 0: return 36
  cfd = tcp_connect("127.0.0.1", port as uint)
  if cfd < 0: return 37
  if tcp_local_port(lwfd as int) != -1: return 38
  if fd_set_nonblock(lwfd as int, true) != -1: return 39
  if tcp_accept(lwfd as int) != -1: return 40
  if close_fd(lwfd) != -1: return 41

  // poll_fds must ignore negative descriptors and must not alias wide descriptors.
  pfds int[2]
  pevs uint[2]
  prev uint[2]
  pfds[0] = -1
  pfds[1] = lwfd as int
  pevs[0] = 1
  pevs[1] = 1
  prev[0] = 99
  prev[1] = 99
  pr = poll_fds(&pfds[0], &pevs[0], &prev[0], 2, 0)
  if pr < 0: return 42
  if prev[0] != 0: return 43
  if (prev[1] & 1) != 0: return 44

  // Listener must remain open and accept the queued connection on the real fd.
  if tcp_local_port(lfd) != port: return 45
  afd = tcp_accept(lfd)
  if afd < 0: return 46
  if close_fd(afd as uint) != 0: return 47
  if close_fd(cfd as uint) != 0: return 48
  if fd_set_nonblock(lfd, true) != 0: return 49
  if fd_set_nonblock(lfd, false) != 0: return 50
  if close_fd(lufd) != 0: return 51

  // Boundary checks: 0x8000_0000 and negative values must be rejected.
  if close_fd(0x8000_0000) != -1: return 52
  if write_fd(0x8000_0000, "x".ptr, 1) != -1: return 53
  if read_fd(-1 as uint, &buf[0], 0) != -1: return 54
  if file_size(0x8000_0000) != -1: return 55
  if tcp_local_port(0x8000_0000 as int) != -1: return 56
  if tcp_accept(0x8000_0000 as int) != -1: return 57
  if fd_set_nonblock(0x8000_0000 as int, true) != -1: return 58
 _ = remove_file(tmp_path)
 0
"""

SIGNAL_ACCEPT_SRC = """import std/signal

main() int uses io mem sync net:
 if !signal.install(): return 1
 trust:
  lfd = tcp_listen("127.0.0.1", 0)
  if lfd < 0: return 2
  port = tcp_local_port(lfd)
  if port <= 0: return 3
  cfd = tcp_connect("127.0.0.1", port as uint)
  if cfd < 0: return 4
  lufd = lfd as uint
  lwfd = 0x1_0000_0000 + lufd
  if tcp_accept(lwfd as int) != -1: return 5
  if tcp_accept(0x8000_0000 as int) != -1: return 6
  if tcp_accept(-1) != -1: return 7
  afd = tcp_accept(lfd)
  if afd < 0: return 8
  if close_fd(afd as uint) != 0: return 9
  if close_fd(cfd as uint) != 0: return 10
  if close_fd(lufd) != 0: return 11
 0
"""

WASM_FD_SRC = """import std/io
import std/log

main() int uses io mem alloc sync:
 tmp_path = "qq_fd_width_wasm_test.dat"
 if args_len() > 1: tmp_path = arg(1)
 wide_out = 0x1_0000_0001 as uint
 wide_zero = 0x1_0000_0000 as uint
 buf byte[8]
 st uint[3]

 // Safe stdlib wrappers must reject wide descriptors without writing to stdout.
 if io.write_all_fd(wide_out as int, "LEAK_IO\\n"): return 1
 ev = log.event("info", "LEAK_LOG")
 ev.emit_fd(wide_out as int)

 trust:
  if write_fd(wide_out, "LEAK_RAW\\n".ptr, 9) != -1: return 2
  if write_fd(wide_out, "".ptr, 0) != -1: return 3
  if read_fd(wide_zero, &buf[0], 4) != -1: return 4
  if read_fd(wide_zero, &buf[0], 0) != -1: return 5
  if close_fd(wide_out) != -1: return 6

  fd = open_fd(tmp_path, 1, 420)
  if fd < 0: return 7
  ufd = fd as uint
  wfd = 0x1_0000_0000 + ufd

  if write_fd(ufd, "abcdef".ptr, 6) != 6: return 8
  if write_fd(wfd, "ZZZZ".ptr, 4) != -1: return 9
  if write_fd(wfd, "".ptr, 0) != -1: return 10
  if pwrite_fd(wfd, "ZZZZ".ptr, 4, 0) != -1: return 11
  if pwrite_fd(wfd, "".ptr, 0, 0) != -1: return 12
  if pread_fd(wfd, &buf[0], 4, 0) != -1: return 13
  if pread_fd(wfd, &buf[0], 0, 0) != -1: return 14
  if truncate_fd(wfd, 2) != -1: return 15
  if file_size(wfd) != -1: return 16
  if file_sync(wfd, false) != -1: return 17
  if file_sync(wfd, true) != -1: return 18
  if seek_fd(wfd, 0, 0) != -1: return 19
  if file_stat(wfd, &st) != -1: return 20
  if close_fd(wfd) != -1: return 21

  // Valid descriptor operations must still succeed after rejected wide calls.
  if file_size(ufd) != 6: return 22
  if file_sync(ufd, false) != 0: return 23
  if seek_fd(ufd, 0, 0) != 0: return 24
  if file_stat(ufd, &st) != 0 || st[0] != 6: return 25
  if close_fd(ufd) != 0: return 26

  rfd = open_fd(tmp_path, 0, 0)
  if rfd < 0: return 27
  rufd = rfd as uint
  rwfd = 0x1_0000_0000 + rufd
  if read_fd(rwfd, &buf[0], 4) != -1: return 28
  if read_fd(rwfd, &buf[0], 0) != -1: return 29
  if pread_fd(rufd, &buf[0], 6, 0) != 6: return 30
  if buf[0] != 'a' || buf[5] != 'f': return 31
  if read_fd(rufd, &buf[0], 6) != 6: return 32
  if buf[0] != 'a' || buf[5] != 'f': return 33
  if close_fd(rufd) != 0: return 34

  // Boundary checks: 0x8000_0000 and negative values must be rejected.
  if close_fd(0x8000_0000) != -1: return 35
  if write_fd(0x8000_0000, "x".ptr, 1) != -1: return 36
  if read_fd(-1 as uint, &buf[0], 0) != -1: return 37
  if file_size(0x8000_0000) != -1: return 38
  if file_stat(0x8000_0000, &st) != -1: return 39
  if file_sync(0x8000_0000, false) != -1: return 40
  if truncate_fd(0x8000_0000, 0) != -1: return 41
  if seek_fd(0x8000_0000, 0, 0) != -1: return 42
 0
"""


WASI_RUNNER = """\
const fs = require("node:fs");
const { WASI } = require("node:wasi");
const wasmPath = process.argv[2];
const wasi = new WASI({ version: "preview1", args: [wasmPath, ...process.argv.slice(3)],
  env: process.env, preopens: { ".": process.cwd() }, returnOnExit: true });
WebAssembly.instantiate(fs.readFileSync(wasmPath), { wasi_snapshot_preview1: wasi.wasiImport })
  .then(({ instance }) => { process.exitCode = wasi.start(instance); })
  .catch((error) => { console.error(error); process.exitCode = 1; });
"""


def check_clean_run(label, command, work, settings):
    run = subprocess.run(command, cwd=work, env=settings, capture_output=True, timeout=30)
    if (run.returncode, run.stdout, run.stderr) != (0, b"", b""):
        raise ValueError(f"{label} failed: exit {run.returncode}, stdout={run.stdout!r}, stderr={run.stderr!r}")


def checked_images(compiler, probe, target, source, folder, settings):
    for profile, release in (("dev", False), ("release", True)):
        work = folder / profile
        work.mkdir(parents=True)
        binary = work / ("checked.wasm" if target.startswith("wasm32") else "checked")
        replay_receipt(compiler, probe, target, source, binary, settings, release=release, cwd=ROOT)
        yield profile, work, binary


def run_posix_target(compiler, probe, target, runner, folder, settings):
    for name, text in (("fd_width", POSIX_FD_SRC), ("signal_accept", SIGNAL_ACCEPT_SRC)):
        case = folder / name
        case.mkdir(parents=True)
        source = case / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        for profile, work, image in checked_images(compiler, probe, target, source, case, settings):
            label = f"{target}/{name}/{profile}"
            if runner is not None:
                data = work / "fd.dat"
                args = (data,) if name == "fd_width" else ()
                check_clean_run(label, [*runner, image, *args], work, settings)
                if data.exists():
                    raise ValueError(f"{label} left its test file behind")
            report(label, runner is not None)


def check_wasm_file(label, command, work, settings):
    name = "fd.dat"
    check_clean_run(label, [*command, name], work, settings)
    if (work / name).read_bytes() != b"abcdef":
        raise ValueError(f"{label} did not preserve the descriptor's file contents")


def run_wasm32(compiler, probe, source, folder, settings, node):
    launcher = build_launcher(compiler, folder, settings) if node else None
    if launcher is not None:
        work = folder / "cli"
        work.mkdir()
        check_wasm_file("wasm32/qq run", [compiler, "run", "-t", "wasm32", source, "--"], work, settings)
    for profile, work, image in checked_images(compiler, probe, "wasm32", source, folder, settings):
        label = f"wasm32/fd_width/{profile}"
        if launcher is not None:
            check_wasm_file(label, node_command(launcher, image, work, settings), work, settings)
        report(label, launcher is not None)


def run_wasm32_wasi(compiler, probe, source, folder, settings, wasmtime, node):
    launcher = None
    if not wasmtime and node:
        launcher = folder / "wasi-runner.cjs"
        launcher.write_text(WASI_RUNNER, encoding="utf-8")
    for profile, work, image in checked_images(compiler, probe, "wasm32-wasi", source, folder, settings):
        label = f"wasm32-wasi/fd_width/{profile}"
        if wasmtime:
            check_wasm_file(label, [wasmtime, "run", f"--dir={work}::.", image], work, settings)
        elif launcher is not None:
            check_wasm_file(label, [node, "--no-warnings", launcher, image], work, settings)
        report(label, bool(wasmtime or launcher))


def report(label, ran):
    print(f"PASS {label} verified " + ("and ran" if ran else "(build only, no runner)"), flush=True)


def find_wasmtime():
    if path := shutil.which("wasmtime"):
        return path
    home = Path.home() / ".wasmtime/bin/wasmtime"
    return home if home.is_file() and os.access(home, os.X_OK) else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", "--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-wasi", action="store_true", help="fail if wasm32-wasi cannot be executed")
    args = parser.parse_args()

    compiler = args.qq.resolve()
    if not compiler.is_file():
        parser.error(f"missing compiler: {compiler}")
    node, wasmtime = shutil.which("node"), find_wasmtime()
    if args.require_wasi and not (wasmtime or node):
        parser.error("wasm32-wasi execution needs Wasmtime or Node.js")

    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_fd_width_direct_") as td:
        temp = Path(td).resolve()
        probe = build_host_probe(compiler, temp, settings)
        for target in TARGETS:
            run_posix_target(compiler, probe, target, direct_runner(target, ROOT), temp / target, settings)
        source = temp / "fd_wasm.qq"
        source.write_text(WASM_FD_SRC, encoding="utf-8")
        node_folder, wasi_folder = temp / "wasm32", temp / "wasm32-wasi"
        node_folder.mkdir()
        wasi_folder.mkdir()
        run_wasm32(compiler, probe, source, node_folder, settings, node)
        run_wasm32_wasi(compiler, probe, source, wasi_folder, settings, wasmtime, node)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
