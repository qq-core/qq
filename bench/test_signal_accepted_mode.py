#!/usr/bin/env python3
"""Verify accepted sockets stay blocking after nonblocking listener calls."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from direct_linux import ROOT, TARGETS, direct_runner

SOURCE = ROOT / "tests/qq/signal_accepted_mode.qq"
COLLISION_SOURCE = ROOT / "tests/qq/signal_accept_collision.qq"


def run(command: list[str], cwd: Path) -> None:
    result = subprocess.run(command, cwd=cwd, timeout=5, check=False)
    if result.returncode:
        raise RuntimeError(f"accepted socket mode fixture returned {result.returncode}: {command}")


def build_c(compiler: Path, source: Path, temp: Path, cc: str) -> Path:
    c_source = temp / f"{source.stem}.c"
    binary = temp / source.stem
    result = subprocess.run(
        [str(compiler), "build", "-t", "c11", "-o", str(c_source), str(source)],
        cwd=ROOT, env={**os.environ, "QQ_STD": str(ROOT / "std")},
        text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"{source.name} C emission failed\n{result.stdout}{result.stderr}")
    command = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-unused-but-set-variable", "-Wno-misleading-indentation", "-O2", str(c_source), "-lm", "-pthread", "-o", str(binary)]
    linked = subprocess.run(
        command,
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    if linked.returncode:
        raise RuntimeError(f"{source.name} C compile failed\n{linked.stdout}{linked.stderr}")
    return binary


def check_listener_flags(temp: Path, cc: str) -> None:
    binary = temp / "listener_flags"
    source = ROOT / "bench/fixtures/signal_listener_flags.c"
    subprocess.run([cc, "-std=c11", "-O2", "-I", str(temp), str(source), "-lm", "-pthread",
                    "-o", str(binary)], cwd=temp, check=True, timeout=60)
    run([str(binary)], temp)


def check_identity_after_eintr(compiler: Path, label: str, temp: Path, cc: str) -> None:
    generated = temp / f"{label}_signal_identity.c"
    result = subprocess.run(
        [str(compiler), "build", "-t", "c11", "-o", str(generated), str(COLLISION_SOURCE)],
        cwd=ROOT, env={**os.environ, "QQ_STD": str(ROOT / "std")},
        text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"{label} identity fixture emission failed\n{result.stdout}{result.stderr}")
    harness = temp / f"{label}_signal_identity_probe.c"
    binary = temp / f"{label}_signal_identity_probe"
    harness.write_text(
        "#define _GNU_SOURCE\n#define _POSIX_C_SOURCE 200809L\n"
        f'#define main qq_generated_main\n#include "{generated.as_posix()}"\n#undef main\n'
        "#include <errno.h>\n#include <sys/socket.h>\n#include <unistd.h>\n"
        "#ifndef SO_COOKIE\n#define SO_COOKIE 57\n#endif\n"
        "static int cookie_calls;\n"
        "int __real_getsockopt(int, int, int, void *, socklen_t *);\n"
        "int __wrap_getsockopt(int fd, int level, int option, void *value, socklen_t *length) {\n"
        " if (level == SOL_SOCKET && option == SO_COOKIE && cookie_calls++ == 0) { errno = EINTR; return -1; }\n"
        " return __real_getsockopt(fd, level, option, value, length);\n}\n"
        "int main(void) {\n"
        " int fd=socket(AF_INET,SOCK_STREAM,0); if(fd<0)return 1; int alias=dup(fd); if(alias<0)return 2;\n"
        " uint64_t a=0,b=0,x=0,y=0;\n"
        " int ok=qq_signal_accept_identity(fd,&a,&b)&&qq_signal_accept_identity(alias,&x,&y);\n"
        " close(alias);close(fd);return ok&&a==x&&b==y&&cookie_calls==0?0:3;\n}\n",
        encoding="utf-8",
    )
    linked = subprocess.run(
        [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-unused-but-set-variable", "-Wno-misleading-indentation", "-O2", str(harness), "-lm", "-pthread", "-Wl,--wrap=getsockopt", "-o", str(binary)],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    if linked.returncode:
        raise RuntimeError(f"{label} identity probe compile failed\n{linked.stdout}{linked.stderr}")
    run([str(binary)], ROOT)


def build_direct(compiler: Path, source: Path, target: str, temp: Path) -> Path:
    binary = temp / f"accepted_mode_{target}"
    result = subprocess.run(
        [str(compiler), "build", "-t", target, "--release", "--verify-output", "-o", str(binary), str(source)],
        cwd=ROOT, env={**os.environ, "QQ_STD": str(ROOT / "std")},
        text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"{target} build failed\n{result.stdout}{result.stderr}")
    return binary


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--qqc", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    cc = shutil.which("cc")
    if not cc:
        raise RuntimeError("accepted socket mode check requires cc")
    qqc, selfhost = args.qqc.resolve(), args.selfhost.resolve()
    linux = sys.platform.startswith("linux")
    targets = TARGETS if linux else ("aarch64",)
    with tempfile.TemporaryDirectory(prefix="qq-signal-accepted-mode-") as raw:
        temp = Path(raw).resolve()
        for source in (SOURCE, COLLISION_SOURCE):
            if source == COLLISION_SOURCE and not linux:
                print("SKIP colliding listener descriptors require Linux /proc/self/fdinfo")
                continue
            label = "accepted socket blocking mode" if source == SOURCE else "colliding listener descriptors"
            repetitions = 3 if source == COLLISION_SOURCE else 1
            for compiler in (qqc, selfhost):
                binary = str(build_c(compiler, source, temp, cc))
                for _ in range(repetitions):
                    run([binary], ROOT)
                if source == SOURCE and linux:
                    check_listener_flags(temp, cc)
            if source == SOURCE and linux:
                print("PASS C11 and CGen preserve listener alias flags across accept")
            print(f"PASS C11 and CGen {label} ({repetitions} run{'s' if repetitions != 1 else ''})")
            for target in targets:
                runner = direct_runner(target, ROOT)
                if runner is None:
                    if target == "x86_64-linux":
                        raise RuntimeError(f"no runner available for {target}")
                    print(f"SKIP direct {target} {label} (no runner)")
                    continue
                binary = build_direct(selfhost, source, target, temp)
                for _ in range(repetitions):
                    run([*runner, str(binary)], ROOT)
                print(f"PASS direct {target} {label} ({repetitions} run{'s' if repetitions != 1 else ''})")
        if linux:
            check_identity_after_eintr(qqc, "c11", temp, cc)
            check_identity_after_eintr(selfhost, "cgen", temp, cc)
            print("PASS C11 and CGen use one fstat identity for duplicate listeners")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
