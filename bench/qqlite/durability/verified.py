"""Build verified qqlite test drivers and select a native or emulated launcher."""
import os
import shlex
import shutil
import subprocess
import sys

from direct_host import direct_runner, matches_target, source_facts
from direct_linux import TARGETS, build_host_probe
from verify_receipts import replay_receipt

from .driver import ROOT


def linux_host(parser, *, required):
    if sys.platform == "linux" and sys.maxsize >= 2**63 - 1:
        return True
    message = "requires 64-bit Linux OFD locks"
    if required:
        parser.error(message)
    print(f"SKIP {message}")
    return False


def executable(runner, image):
    if not runner:
        return image
    # Lock tests signal and wait for the runner's PID.
    launcher = image.with_suffix(".sh")
    launcher.write_text(f'#!/bin/sh\nexec {shlex.join((*runner, str(image)))} "$@"\n', encoding="utf-8")
    launcher.chmod(0o700)
    return launcher


def verified_drivers(qq, folder, settings, sources, *, targets=TARGETS, wasmtime=None):
    compiler = shutil.which(qq)
    if compiler is None:
        raise ValueError(f"compiler is not executable: {qq}")
    # All builds must use the compiler selected by the caller before cwd changes.
    qq = os.path.abspath(compiler)
    runners = {target: direct_runner(target, ROOT) for target in targets}
    for target, runner in runners.items():
        if runner is None:
            raise ValueError(f"{target} requires a native host or an emulator")
    if wasmtime is not None:
        runner = shutil.which(wasmtime)
        if runner is None:
            raise ValueError(f"Wasmtime is not executable: {wasmtime}")
        runners["wasm32-wasi"] = (os.path.abspath(runner), "run")
    probe = build_host_probe(qq, folder, settings)
    for release in (False, True):
        profile = "release" if release else "dev"
        references = {}
        for target, runner in runners.items():
            work = folder / f"{target}-{profile}"
            work.mkdir()
            images = {}
            for source in sources:
                name = source.stem
                image = work / name
                proof = replay_receipt(qq, probe, target, source, image, settings, release=release, cwd=ROOT)
                if not matches_target(image.read_bytes(), target):
                    raise ValueError(f"{target} {profile} {name} has the wrong artifact format or CPU")
                references[name] = source_facts(proof, references.get(name), source, target)
                images[name] = executable(runner, image)
            yield work, f"{target} {profile} verified", images


def compare_outputs(commands, data, case, status, *, check_stderr=True):
    expected = None
    for label, command in commands:
        run = subprocess.run(command, input=data, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE if check_stderr else None, timeout=30)
        stderr = run.stderr or b""
        if run.returncode != status or stderr or bool(run.stdout) != (status == 0):
            raise ValueError(f"{label} {case}: expected exit {status}, got {run.returncode} with "
                             f"{len(run.stdout)} stdout bytes and stderr {stderr[:160]!r}")
        if expected is None:
            expected = run.stdout
        elif run.stdout != expected:
            raise ValueError(f"{label} {case}: output differs from {commands[0][0]}")
    return expected
