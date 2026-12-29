#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check file lock ownership, process contention and cooperative handoff."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time

from direct_host import OutputMismatch, direct_runner, require_output

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/qq/fs_file_lock.qq"
INTERP_SOURCE = ROOT / "tests/qq/fs_file_lock_interp.qq"
EXPECTED = {
    "local": b"lifecycle ok\n",
    "holder": b"holder ok\n",
    "contend": b"contention ok\n",
    "waiter": b"handoff ok\n",
    "verify": b"exclusive ownership ok\n",
    "guest": b"guest deadline ok\n",
    "raw": b"raw action and descriptor reuse ok\n",
}
DATA = b"lock\n"
RUN_TIMEOUT = 20
TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64", "x86_64-windows")


@contextmanager
def child(prefix, mode, work, env, *, control=False):
    with (work / f"{mode}.out").open("wb") as stdout, (work / f"{mode}.err").open("wb") as stderr:
        stdin = subprocess.PIPE if control else subprocess.DEVNULL
        proc = subprocess.Popen(
            [*prefix, mode], cwd=work, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
        )
        try:
            yield proc
        finally:
            if proc.stdin is not None:
                # A failed control flush can fail again on close. Still reap the child.
                with suppress(OSError):
                    proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)


def observation(proc, mode, work):
    return proc.returncode, (work / f"{mode}.out").read_bytes(), (work / f"{mode}.err").read_bytes()


def complete(proc, mode, work, *, expected=None, text_stdio=False):
    proc.wait(timeout=RUN_TIMEOUT)
    status, out, err = observation(proc, mode, work)
    if expected is None:
        expected = EXPECTED[mode]
        # The Windows CRT can translate LF in a C11 program or a C11-hosted interpreter.
        if text_stdio and os.name == "nt" and out.endswith(b"\r\n"):
            expected = expected[:-1] + b"\r\n"
    require_output(mode, status, out, err, expected)


def live_until_marker(proc, mode, marker, work):
    deadline = time.monotonic() + RUN_TIMEOUT
    while not (work / marker).is_file():
        if proc.poll() is not None:
            raise OutputMismatch(f"{mode} exited before {marker} appeared", *observation(proc, mode, work))
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{mode} did not publish {marker} within {RUN_TIMEOUT}s")
        time.sleep(0.01)


def send_control(proc, command, *, close=True):
    if proc.stdin is None:
        raise RuntimeError("missing lock control pipe")
    proc.stdin.write(command)
    if close:
        proc.stdin.close()
    else:
        proc.stdin.flush()


def exercise(prefix, label, work, env, *, text_stdio=False):
    def finish(proc, mode):
        complete(proc, mode, work, text_stdio=text_stdio)

    work.mkdir()
    (work / "data").write_bytes(DATA)
    with child(prefix, "local", work, env) as local:
        finish(local, "local")
    with child(prefix, "holder", work, env, control=True) as holder:
        live_until_marker(holder, "holder", "held", work)
        with child(prefix, "contend", work, env) as contender:
            finish(contender, "contend")
        with child(prefix, "waiter", work, env, control=True) as waiter:
            live_until_marker(waiter, "waiter", "waiting", work)
            try:
                waiter.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise OutputMismatch("waiter exited before release", *observation(waiter, "waiter", work))
            if holder.poll() is not None:
                raise OutputMismatch("holder exited before release", *observation(holder, "holder", work))
            (work / "release").touch()
            send_control(holder, b"r")
            finish(holder, "holder")
            live_until_marker(waiter, "waiter", "acquired", work)
            with child(prefix, "verify", work, env) as verifier:
                finish(verifier, "verify")
            send_control(waiter, b"d")
            finish(waiter, "waiter")
    if (work / "data").read_bytes() != DATA:
        raise AssertionError("file locking changed the data")
    if label:
        print(f"PASS {label}", flush=True)


def exercise_guest(prefix, mode, case, env=None, *, text_stdio=False):
    case.mkdir()
    (case / "data").write_bytes(DATA)
    if mode == "raw":
        (case / "replacement").write_bytes(DATA)
    with child(prefix, mode, case, env) as proc:
        complete(proc, mode, case, text_stdio=text_stdio)


def exercise_interp(compiler, work, env):
    work.mkdir()
    for mode, label in (("guest", "blocking guest deadline"), ("raw", "raw action and descriptor reuse")):
        prefix = [str(compiler), "run", "-t", "interp", "--strict-borrows"]
        if mode == "raw":
            prefix.append("--interleave=1")
        exercise_guest([*prefix, str(INTERP_SOURCE), "--"], mode, work / mode, env, text_stdio=True)
        print(f"PASS selfhost interp {label} (native host)", flush=True)


def check_command(command, cwd, env):
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=90)
    if result.returncode != 0:
        raise AssertionError(f"{command!r} returned {result.returncode}\n{result.stdout}{result.stderr}")


def native_targets():
    system = platform.system()
    arch = platform.machine().lower()
    if system == "Linux":
        return TARGETS[:3]
    if system == "Darwin" and arch in ("aarch64", "arm64"):
        return ("aarch64",)
    if system == "Windows" and arch in ("x86_64", "amd64"):
        return ("x86_64-windows",)
    return ()


def runner(target, wine):
    if target != "x86_64-windows":
        return direct_runner(target, ROOT)
    if platform.system() == "Windows":
        return ()
    candidate = (shutil.which(str(wine)) or wine) if wine else (
        shutil.which("wine64") or shutil.which("wine") or "/usr/lib/wine/wine64")
    if Path(candidate).is_file() and os.access(candidate, os.X_OK):
        return (str(Path(candidate).resolve()),)
    if wine:
        raise FileNotFoundError(f"Wine loader is unavailable: {wine}")
    return None


@contextmanager
def runner_environment(target, prefix, work, env):
    if target != "x86_64-windows" or not prefix:
        yield env
        return
    settings = {**env}
    settings.setdefault("WINEDEBUG", "-all")
    if settings.get("WINEPREFIX"):
        settings["WINEPREFIX"] = str(Path(settings["WINEPREFIX"]).resolve())
        yield settings
        return

    settings["WINEPREFIX"] = str(work / "wineprefix")
    settings["WINEARCH"] = "win64"
    settings.setdefault("WINEDLLOVERRIDES", "mscoree,mshtml=")
    loader = Path(prefix[0]).resolve()
    servers = [loader.with_name("wineserver64"), loader.with_name("wineserver"), shutil.which("wineserver")]
    server = next((str(path) for path in servers if path and Path(path).is_file()), None)
    try:
        log = work / "wineboot.log"
        with log.open("wb") as output:
            boot = subprocess.run(
                [*prefix, "wineboot", "--init"], cwd=work, env=settings, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, timeout=90,
            )
        if boot.returncode != 0:
            raise AssertionError(f"wineboot returned {boot.returncode}: {log.read_text(errors='replace')}")
        yield settings
    finally:
        if server:
            subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=5)


def main():
    exe = ".exe" if os.name == "nt" else ""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path)
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--cc", default="clang")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", help="Wine loader path for the explicit Windows target")
    parser.add_argument("--targets", nargs="*", choices=TARGETS, default=native_targets())
    args = parser.parse_args()
    if args.qq is None and args.qqc is None:
        args.qq = ROOT / f"bin/qq{exe}"
        args.qqc = ROOT / f"target/release/qqc{exe}"
    env = {**os.environ, "QQ_STD": str(args.std.resolve())}
    with tempfile.TemporaryDirectory(prefix="qq_file_lock_") as tmp:
        temp = Path(tmp)
        for role, compiler in (("stage0", args.qqc), ("selfhost", args.qq)):
            if compiler is None:
                continue
            compiler = compiler.resolve()
            interp = [str(compiler), "run", "-t", "interp"]
            if role == "selfhost":
                interp.append("--strict-borrows")
            interp.extend([str(SOURCE), "--"])
            exercise(interp, f"{role} interp (native host)", temp / f"{role}_interp", env,
                     text_stdio=role == "selfhost")
            if role == "selfhost":
                exercise_interp(compiler, temp / "selfhost_interp_guests", env)
            source = temp / f"{role}.c"
            binary = temp / f"{role}_c11{exe}"
            check_command([str(compiler), "build", "--release", "-t", "c11", "-o", str(source), str(SOURCE)],
                  temp, env)
            cc = [args.cc, "-std=c11", "-O2"]
            if os.name != "nt":
                cc.append("-pthread")
            check_command([*cc, str(source), "-o", str(binary)], temp, env)
            exercise([str(binary)], f"{role} C11 (native)", temp / f"{role}_c11_run", env, text_stdio=True)

        if args.qq is None:
            return
        for target in dict.fromkeys(args.targets):
            prefix = runner(target, args.wine)
            if prefix is None:
                print(f"SKIP {target}: no runner", flush=True)
                continue
            binary = temp / (f"direct_{target}" + (".exe" if target == "x86_64-windows" else ""))
            check_command([str(args.qq.resolve()), "build", "--release", "--verify-output", "-t", target,
                   "-o", str(binary), str(SOURCE)], temp, env)
            kind = f"emulated by {Path(prefix[0]).name}" if prefix else "native"
            with runner_environment(target, prefix, temp, env) as settings:
                exercise([*prefix, str(binary)], f"selfhost {target} ({kind})", temp / f"run_{target}", settings)


if __name__ == "__main__":
    main()
