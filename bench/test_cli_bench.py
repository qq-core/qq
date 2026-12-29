#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify benchmark samples, child argument boundaries and build isolation."""

from __future__ import annotations

import argparse
import errno
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = '''import std/fs
import std/io
import std/os

main() int uses io:
 if os.argc()!=3||os.argv(1)!="--help"||os.argv(2)!="": return 40
 f=fs.open_append("paths") !_: return 41
 defer f.close()
 f.write_all(os.argv(0)) !_: return 42
 f.write_all("\\n") !_: return 43
 // A second build would fail after the first warmup.
 fs.write_all("probe.qq","invalid !!") !_: return 44
 io.println("child output")
 0
'''
CHILD = '''import json, sys
from pathlib import Path

log = Path("calls")
with log.open("a", encoding="utf-8") as out:
    out.write(json.dumps(sys.argv[2:]) + "\\n")
sys.stdout.buffer.write(b"stdout\\0\\xff")
sys.stderr.buffer.write(b"stderr\\0\\xff")
if len(log.read_bytes().splitlines()) == int(sys.argv[1]):
    sys.exit(31)
'''

RUNNER = '''import json, sys
from pathlib import Path

binary = Path(sys.argv[1])
with binary.open("rb") as program:
    header = program.read(20)
record = (header[:6].hex(), int.from_bytes(header[18:20], "little"), str(binary), sys.argv[2:])
with Path("runner.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\\n")
'''


def verify(stats: dict, warmup: int, runs: int) -> None:
    assert stats["ok"] and (stats["warmup"], stats["runs"]) == (warmup, runs), stats
    assert stats["p95_method"] == "nearest_rank", stats
    times = sorted(stats["samples_ns"])
    assert len(times) == runs and all(type(value) is int and value > 0 for value in times)
    assert stats["min_ns"] == times[0] and stats["max_ns"] == times[-1]
    assert stats["median_ns"] == (times[(runs - 1) // 2] + times[runs // 2]) // 2
    assert stats["p95_ns"] == times[(runs * 95 - 1) // 100]


def check_cross_runner(compiler, root, settings, result):
    if sys.platform != "linux":
        return
    with compiler.open("rb") as binary:
        header = binary.read(20)
    if header[:6] != b"\x7fELF\x02\x01":
        return
    host = int.from_bytes(header[18:20], "little")
    arch, machine = ("x86_64", 62) if host == 183 else ("aarch64", 183)
    runner = f"qemu-{arch}"
    tools = root / "cross tools"
    tools.mkdir()
    shim = tools / runner
    shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I ./runner.py "$@"\n')
    shim.chmod(0o755)
    (root / "runner.py").write_text(RUNNER)
    (root / "cross.qq").write_text("main() int: 0\n")
    settings["PATH"] = os.pathsep.join((str(tools), settings["PATH"]))
    sentinels = ["--help", "", "two words"]
    target = f"{arch}-linux"
    report = result("--runs", "2", "-t", target, "cross.qq", "--", *sentinels)
    verify(report, 1, 2)
    assert (report["target"], report.get("runner")) == (target, runner), report
    rows = [json.loads(line) for line in (root / "runner.jsonl").read_text().splitlines()]
    assert len(rows) == 3 and len({row[2] for row in rows}) == 1, rows
    assert all((elf, actual, args) == (header[:6].hex(), machine, sentinels) for elf, actual, _, args in rows), rows
    # A Linux compiler must still dispatch the foreign program through QEMU with a stale OS marker.
    subprocess.run(
        [compiler, "run", "-t", target, "cross.qq", "--", *sentinels],
        capture_output=True, cwd=root, env=dict(settings, OS="Windows_NT"), timeout=30, check=True,
    )
    calls = [json.loads(line) for line in (root / "runner.jsonl").read_text().splitlines()]
    if len(calls) != 4 or calls[:3] != rows or calls[-1][:2] != rows[0][:2] or calls[-1][3] != sentinels:
        raise ValueError(f"unexpected Linux runner calls {calls}")
    native = {62: "x86_64-linux", 183: "aarch64-linux", 243: "riscv64-linux"}.get(host)
    if native is None:
        return
    settings["PATH"] = ""
    report = result("--warmup", "0", "--runs", "1", "-t", native, "cross.qq")
    verify(report, 0, 1)
    assert report["target"] == native and "runner" not in report, report
    artifact = root / "cross-direct"
    subprocess.run(
        [compiler, "build", "--release", "-t", target, "-o", artifact, "cross.qq"],
        capture_output=True, cwd=root, env=settings, timeout=30, check=True,
    )
    # Check kernel support independently before requiring the binfmt result.
    try:
        direct = subprocess.run([artifact], capture_output=True, cwd=root, env=settings, timeout=10)
    except OSError as exc:
        if exc.errno in (errno.ENOEXEC, errno.ENOENT):
            return
        raise
    if direct.returncode != 0:
        return
    report = result("--warmup", "0", "--runs", "1", "-t", target, "cross.qq")
    verify(report, 0, 1)
    assert (report["target"], report.get("runner")) == (target, "binfmt_misc"), report


def check(compiler: Path, root: Path) -> None:
    tmp = root / "temp dir"
    tmp.mkdir()
    paths = os.pathsep.join([str(compiler.parent), *os.get_exec_path()])
    settings = {"PATH": paths, "QQ_STD": str(ROOT / "std"), "TMPDIR": str(tmp)}

    def run(*args: str, status: int = 0, name: str = str(compiler)) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [name, "bench", *args], capture_output=True, cwd=root, timeout=30, env=settings
        )
        assert proc.returncode == status, (args, proc.returncode, proc.stderr[:500])
        return proc

    def result(*args: str, status: int = 0, **kwargs) -> dict:
        proc = run("--json", *args, status=status, **kwargs)
        data = json.loads(proc.stdout)
        if status:
            assert data["ok"] is False and "samples_ns" not in data and "median_ns" not in data
        else:
            assert not proc.stderr, proc.stderr[:500]
        return data

    (root / "child.py").write_text(CHILD)
    log = root / "calls"
    cmd = ["--", sys.executable, "child.py"]
    sentinels = ["--json", "--help", "", "$((1+2))", "two words", "--", "*.py"]
    report = result("--runs", "20", "--warmup", "2", *cmd, "0", *sentinels)
    verify(report, 2, 20)
    assert report["target"] is None and "runner" not in report
    assert [json.loads(line) for line in log.read_text().splitlines()] == [sentinels] * 22
    log.unlink()
    for failure, phase, index in (("1", "warmup", 1), ("3", "run", 2)):
        proc = run("--json", *cmd, failure, status=1)
        assert json.loads(proc.stdout) == {
            "ok": False, "phase": phase, "iteration": index,
            "err": "process failed", "exit_code": 31,
        }
        assert proc.stderr == b"stderr\0\xff", proc
        assert len(log.read_bytes().splitlines()) == int(failure)
        log.unlink()
    failed_text = run("--warmup", "0", "--runs", "1", *cmd, "1", status=1)
    assert not failed_text.stdout
    assert failed_text.stderr == b"stderr\0\xff\nqq bench: run 1: process failed (31)\n", failed_text
    log.unlink()
    text = run("--warmup", "0", "--runs", "1", *cmd, "0", "--json")
    assert b"warmup=0 runs=1 median=" in text.stdout and not text.stderr
    assert b"(nearest rank)" in text.stdout
    log.unlink()

    for flags in (("--runs", "0"), ("--runs", "18446744073709551616"),
                  ("--warmup", "-1"), ("--warmup", "10001"), ("-t", "native"),
                  ("--runs", "1", "--runs", "3"), ("--warmup",)):
        assert result(*flags, *cmd, "0", status=2)["phase"] == "usage"
    assert not log.exists()
    bad = run("--runs", "bad", "--", "true", status=2)
    assert not bad.stdout and bad.stderr.count(b"usage:") == 1
    missing = result("--", str(root / "missing-bench-command"), status=1)
    assert missing == {
        "ok": False, "phase": "warmup", "err": "cannot run process", "iteration": 1,
    }, missing
    if os.name == "posix":
        # A delivered code of -1 must remain separate from capture failure.
        number = signal.SIGHUP.value
        flags = ["--warmup", "0", "--runs", "1"]
        child = [
            "--", sys.executable, "-c",
            "import os, signal, sys\n"
            "number, mode = int(sys.argv[1]), sys.argv[2]\n"
            "os.write(1, b'child stdout marker\\n')\n"
            "os.write(2, b'child stderr marker\\n')\n"
            "if mode == 'signal':\n"
            "    signal.signal(number, signal.SIG_DFL)\n"
            "    os.kill(os.getpid(), number)\n"
            "raise SystemExit(128 + number)",
        ]
        for mode, message, key, value in (
            ("signal", "process terminated by signal", "signal", number),
            ("exit", "process failed", "exit_code", 128 + number),
        ):
            proc = run("--json", *flags, *child, str(number), mode, status=1)
            data = json.loads(proc.stdout)
            assert data == {"ok": False, "phase": "run", "iteration": 1, "err": message, key: value}, data
            assert proc.stderr == b"child stderr marker\n", proc
        term = signal.SIGTERM.value
        text_signal = run(*flags, *child, str(term), "signal", status=1)
        assert not text_signal.stdout
        assert text_signal.stderr == (
            f"child stderr marker\nqq bench: run 1: process terminated by signal ({term})\n".encode()
        ), text_signal
    limit = result("--warmup", "0", "--", sys.executable, "-c",
                   "import sys\nsys.stdout.buffer.write(bytes(16 * 1024 * 1024 + 1))", status=1)
    assert limit["phase"] == "run" and "16 MiB" in limit["err"]
    assert "signal" not in limit and "exit_code" not in limit, limit

    (root / "probe.qq").write_text(PROBE)
    default = subprocess.run(
        [compiler, "build", "--release", "--receipt", "-", "-o", "default-build", "probe.qq"],
        capture_output=True, cwd=root, env=settings, timeout=30, check=True,
    )
    expected = json.loads(default.stdout)["target"]
    built = result("probe.qq", "--", "--help", "", name=compiler.name)
    verify(built, 1, 9)
    assert built["target"] == expected and built["release"] is True, built
    artifacts = (root / "paths").read_text().splitlines()
    assert len(artifacts) == 10 and len(set(artifacts)) == 1
    assert not Path(artifacts[0]).exists()
    assert Path(artifacts[0]).parent.parent.resolve() == tmp.resolve()
    assert result("probe.qq", status=1)["phase"] == "build"
    (root / "explicit.qq").write_text("main(): _=1\n")
    explicit = result("--warmup", "0", "--runs", "1", "-t", "native", "explicit.qq")
    verify(explicit, 0, 1)
    assert explicit["target"] == "native" and explicit["release"] is True and "runner" not in explicit, explicit
    check_cross_runner(compiler, root, settings, result)
    assert not list(tmp.iterdir())


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run this benchmark check without Python optimization")
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    with tempfile.TemporaryDirectory(prefix="qq-bench-") as directory:
        check(parser.parse_args().qq.resolve(), Path(directory))
    print("CLI benchmark checks passed")
