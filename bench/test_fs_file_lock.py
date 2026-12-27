#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check file lock ownership, process contention and cooperative handoff."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/qq/fs_file_lock.qq"
INTERP_SOURCE = ROOT / "tests/qq/fs_file_lock_interp.qq"
EXPECTED = {
    "local": "lifecycle ok\n",
    "holder": "holder ok\n",
    "contend": "contention ok\n",
    "waiter": "handoff ok\n",
    "verify": "exclusive ownership ok\n",
    "guest": "guest deadline ok\n",
    "raw": "raw action and descriptor reuse ok\n",
}
DATA = b"lock\n"
RUN_TIMEOUT = 20
TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64", "x86_64-windows")


@contextmanager
def child(prefix, mode, work, env):
    with (work / f"{mode}.out").open("wb") as stdout, (work / f"{mode}.err").open("wb") as stderr:
        stdin = subprocess.PIPE if mode in ("holder", "waiter") else subprocess.DEVNULL
        proc = subprocess.Popen(
            [*prefix, mode], cwd=work, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
        )
        try:
            yield proc
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)


def observation(proc, mode, work):
    return (
        proc.returncode,
        (work / f"{mode}.out").read_text(encoding="utf-8", errors="replace"),
        (work / f"{mode}.err").read_text(encoding="utf-8", errors="replace"),
    )


def complete(proc, mode, work):
    try:
        proc.wait(timeout=RUN_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(f"{mode} did not finish within {RUN_TIMEOUT}s") from exc
    rc, stdout, stderr = observation(proc, mode, work)
    if rc != 0 or stdout != EXPECTED[mode]:
        raise AssertionError(f"{mode} returned {rc}, stdout={stdout!r}, stderr={stderr!r}")


def live_until_marker(proc, mode, marker, work):
    deadline = time.monotonic() + RUN_TIMEOUT
    while not (work / marker).is_file():
        if proc.poll() is not None:
            raise AssertionError(f"{mode} exited before {marker} appeared: {observation(proc, mode, work)!r}")
        if time.monotonic() >= deadline:
            raise AssertionError(f"{mode} did not publish {marker} within {RUN_TIMEOUT}s")
        time.sleep(0.01)


def send_control(proc, command):
    assert proc.stdin is not None
    proc.stdin.write(command)
    proc.stdin.close()


def exercise(prefix, label, work, env):
    work.mkdir()
    (work / "data").write_bytes(DATA)
    with child(prefix, "local", work, env) as local:
        complete(local, "local", work)
    with child(prefix, "holder", work, env) as holder:
        live_until_marker(holder, "holder", "held", work)
        with child(prefix, "contend", work, env) as contender:
            complete(contender, "contend", work)
        with child(prefix, "waiter", work, env) as waiter:
            live_until_marker(waiter, "waiter", "waiting", work)
            try:
                waiter.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise AssertionError(f"waiter exited before release: {observation(waiter, 'waiter', work)!r}")
            if holder.poll() is not None:
                raise AssertionError(f"holder exited before release: {observation(holder, 'holder', work)!r}")
            (work / "release").touch()
            send_control(holder, b"r")
            complete(holder, "holder", work)
            live_until_marker(waiter, "waiter", "acquired", work)
            with child(prefix, "verify", work, env) as verifier:
                complete(verifier, "verify", work)
            send_control(waiter, b"d")
            complete(waiter, "waiter", work)
    if (work / "data").read_bytes() != DATA:
        raise AssertionError("file locking changed the data")
    if label:
        print(f"PASS {label}", flush=True)


def exercise_guest(prefix, mode, case, env=None):
    case.mkdir()
    (case / "data").write_bytes(DATA)
    if mode == "raw":
        (case / "replacement").write_bytes(DATA)
    with child(prefix, mode, case, env) as proc:
        complete(proc, mode, case)


def exercise_interp(compiler, work, env):
    work.mkdir()
    for mode, label in (("guest", "blocking guest deadline"), ("raw", "raw action and descriptor reuse")):
        prefix = [str(compiler), "run", "-t", "interp", "--strict-borrows"]
        if mode == "raw":
            prefix.append("--interleave=1")
        exercise_guest([*prefix, str(INTERP_SOURCE), "--"], mode, work / mode, env)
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
    if platform.system() == "Windows" and platform.machine().lower() in ("x86_64", "amd64"):
        return ()
    candidate = wine or shutil.which("wine64") or shutil.which("wine") or "/usr/lib/wine/wine64"
    if Path(candidate).is_file() and os.access(candidate, os.X_OK):
        return (str(candidate),)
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
    parser.add_argument("--wine", type=Path, help="Wine loader path for the explicit Windows target")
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
            exercise(interp, f"{role} interp (native host)", temp / f"{role}_interp", env)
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
            exercise([str(binary)], f"{role} C11 (native)", temp / f"{role}_c11_run", env)

        if args.qq is None:
            return
        for target in dict.fromkeys(args.targets):
            prefix = runner(target, args.wine.resolve() if args.wine else None)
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
