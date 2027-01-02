#!/usr/bin/env python3
"""Check Selfhost CGen signal-only, poll and accept output."""

from __future__ import annotations

import argparse
import ctypes
import os
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import signal_c11_fixtures as c11
else:
    import signal_c11_fixtures as c11

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "bench/fixtures"
STACK_PROFILES = {
    "checked": (),
    "release": ("--release",),
    "debug": ("-g",),
    "release-debug": ("--release", "-g"),
}
STACK_CASES = {
    "normal": b"joined\n",
    "main": b"0\n1\n",
    "worker": b"1\n0\n",
    "both": b"0\n0\n",
    "host": b"1\n1\n",
    "host-short": b"0\n1\n",
    "small-external": b"small external thread joined\n",
}
SOURCES = (
    ROOT / "tests/qq/signal_cgen_only.qq",
    ROOT / "tests/qq/signal_cgen_wait.qq",
    ROOT / "tests/qq/signal_cgen_accept.qq",
)


def compile_fixture(compiler: Path, source: Path, temp: Path, cc: str, *, strict: bool = False) -> Path:
    c_source = temp / f"{source.stem}.c"
    binary = temp / source.stem
    built = subprocess.run(
        [str(compiler), "build", "-t", "c11", "-o", str(c_source), str(source)],
        cwd=ROOT,
        env={**os.environ, "QQ_STD": str(ROOT / "std")},
        text=True,
        capture_output=True,
        check=False,
    )
    if built.returncode:
        raise RuntimeError(f"{source.name} CGen emission failed\n{built.stdout}{built.stderr}")
    flags = ("-std=c11", "-Wall", "-Wextra", "-Werror") if strict else ()
    linked = subprocess.run(
        [cc, *flags, "-O2", str(c_source), "-lm", "-pthread", "-o", str(binary)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if linked.returncode:
        label = "strict" if strict else "CGen"
        raise RuntimeError(f"{source.name} {label} C compile failed\n{linked.stdout}{linked.stderr}")
    return binary


def run_stack_command(*args: str | Path, stdout: bytes = b"") -> None:
    cmd = tuple(map(str, args))
    proc = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                          capture_output=True, timeout=120, check=False)
    if (proc.returncode, proc.stdout, proc.stderr) != (0, stdout, b""):
        raise RuntimeError(f"{cmd}: {proc.returncode} {proc.stdout!r} {proc.stderr!r}")


def check_stack(compiler: Path, temp: Path, cc: str) -> None:
    for profile, flags in STACK_PROFILES.items():
        generated = temp / "c11_linux_signal_stack.c"
        binary = temp / f"c11_linux_signal_stack-{profile}"
        run_stack_command(compiler, "build", "-t", "c11", *flags, "-o", generated,
                          FIXTURES / "c11_linux_signal_stack.qq")
        run_stack_command(cc, "-std=c11", "-O2", "-pthread", "-I", temp, "-Wl,--wrap=sigaltstack",
                          FIXTURES / "c11_linux_signal_wrap.c", "-lm", "-o", binary)
        for mode, expected in STACK_CASES.items():
            run_stack_command(binary, mode, stdout=expected)
        print(f"PASS C11 Linux alternate stack and worker lifetime ({profile})", flush=True)


def check_accept_platform_headers(temp: Path) -> None:
    source = (temp / "signal_cgen_accept.c").read_text()
    for header in ("pthread.h", "poll.h"):
        if f"#ifndef _WIN32\n#include <{header}>\n#endif\n" not in source:
            raise RuntimeError(f"CGen {header} include is not guarded on Windows")
    if "#define QQ_WINSOCK 1" not in source or "#ifndef _WIN32\n#include <sys/ioctl.h>\n" not in source:
        raise RuntimeError("CGen signal accept must leave Windows sockets to the shared Winsock helper")
    if mingw := shutil.which("x86_64-w64-mingw32-gcc"):
        subprocess.run(
            [mingw, "-std=c11", "-Werror=implicit-function-declaration", temp / "signal_cgen_accept.c",
             "-lws2_32", "-o", temp / "accept.exe"],
            cwd=temp, check=True, timeout=60,
        )


def check_shared_runtime_source(temp: Path) -> None:
    emitted = (temp / "signal_cgen_accept.c").read_bytes()
    for name in ("signal_stack", "signal_runtime", "signal_accept"):
        if emitted.count(c11.cgen_source(name).encode()) != 1:
            raise RuntimeError(f"Expected one copy of {name} in the C11 output")
    print("PASS Selfhost emits the shared C11 signal runtime and accept helper")


def check_full_pipe_handler_errno(temp: Path, cc: str) -> None:
    if os.name != "posix":
        return
    generated = temp / "signal_cgen_only.c"
    harness = temp / "signal_cgen_errno.c"
    binary = temp / "signal_cgen_errno"
    harness.write_text(
        f'#define main qq_generated_main\n#include "{generated.as_posix()}"\n#undef main\n'
        "int main(void) {\n"
        "#ifdef QQ_LINUX_SIGNAL_STACK_SIZE\n qq_prepare_main_signal_stack();\n#endif\n"
        " if (!qq_signal_install()) return 1;\n"
        " int fd = atomic_load_explicit(&qq_signal_wfd1, memory_order_relaxed) - 1;\n"
        " if (fd < 0) return 2;\n"
        " unsigned char bytes[4096] = {0};\n"
        " for (;;) { ssize_t n = write(fd, bytes, sizeof(bytes));\n"
        "  if (n > 0) continue;\n"
        "  if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;\n"
        "  return 3;\n"
        " }\n"
        " errno = EDOM;\n"
        " qq_signal_handler(SIGINT);\n"
        " if (errno != EDOM) return 4;\n"
        " if (atomic_load_explicit(&qq_signal_pending, memory_order_relaxed) != SIGINT) return 5;\n"
        " return 0;\n"
        "}\n"
    )
    linked = subprocess.run(
        [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
         "-Wno-misleading-indentation", "-O2", str(harness), "-lm", "-pthread", "-o", str(binary)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if linked.returncode:
        raise RuntimeError(f"CGen full-pipe errno compile failed\n{linked.stdout}{linked.stderr}")
    if subprocess.run([str(binary)], cwd=ROOT, check=False).returncode:
        raise RuntimeError("CGen full-pipe signal handler did not preserve errno")
    print("PASS CGen full-pipe signal handler preserves errno")


def check_accept_identity(temp: Path, cc: str) -> None:
    # Exercise the Darwin lookup in isolation, including on hosts without libproc.
    emitted = (temp / "signal_cgen_accept.c").read_text()
    start = emitted.index("static int qq_signal_accept_identity(")
    end = emitted.index("\n}", start) + 2
    (temp / "signal_accept_identity.h").write_text(emitted[start:end] + "\n")
    fixture = ROOT / "bench/fixtures/signal_accept_identity.c"
    binary = temp / "signal_accept_identity"
    subprocess.run([cc, "-std=c11", "-O2", "-I", temp, fixture, "-o", binary], check=True, timeout=60)
    subprocess.run([binary], check=True, timeout=10)
    print("PASS CGen Darwin accept identity retries only fresh interruptions")


def check_accept_gate_cache(temp: Path, cc: str) -> None:
    harness = temp / "signal_accept_gate_cache.c"
    binary = harness.with_suffix("")
    generated = temp / "signal_cgen_accept.c"
    fixture = ROOT / "bench/fixtures/signal_accept_gate_cache.c"
    harness.write_bytes(
        b"#define main qq_generated_main\n" + generated.read_bytes() + b"\n#undef main\n" + fixture.read_bytes()
    )
    subprocess.run([cc, "-std=c11", "-O2", harness, "-lm", "-pthread", "-o", binary], check=True, timeout=60)
    subprocess.run([binary], cwd=temp, check=True, timeout=10)
    print("PASS CGen accept gate cache releases peak usage and reuses idle gates")


def run_signal(binary: Path, sig: signal.Signals, ready_line: str) -> None:
    proc = subprocess.Popen(
        [str(binary)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        if proc.stdout is None:
            raise RuntimeError("fixture stdout was not captured")
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ)
        ready = selector.select(timeout=5)
        selector.close()
        line = proc.stdout.readline().strip() if ready else ""
        if line != ready_line:
            raise RuntimeError(f"{binary.name} did not reach {ready_line}")
        proc.send_signal(sig)
        status = proc.wait(timeout=5)
        if status != sig:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"{binary.name} returned {status} for {sig.name}\n{err}")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        raise


def check_library(compiler: Path, temp: Path) -> None:
    target = "dylib" if sys.platform == "darwin" else "so"
    suffix = ".dylib" if target == "dylib" else ".so"
    library = temp / f"libsignal_cgen{suffix}"
    source = ROOT / "tests/qq/signal_library.qq"
    built = subprocess.run(
        [str(compiler), "build", "-t", target, "-o", str(library), str(source)],
        cwd=ROOT,
        env={**os.environ, "QQ_STD": str(ROOT / "std")},
        text=True,
        capture_output=True,
        check=False,
    )
    if built.returncode:
        raise RuntimeError(f"CGen signal library build failed\n{built.stdout}{built.stderr}")
    lib = ctypes.CDLL(str(library))
    install = lib.signal_install_probe
    install.restype = ctypes.c_bool
    take = lib.signal_take_probe
    take.restype = ctypes.c_int64
    seen: list[int] = []
    previous = signal.signal(signal.SIGTERM, lambda sig, frame: seen.append(sig))
    try:
        if install() or take() != 0:
            raise RuntimeError("CGen library installed process signal callbacks")
        os.kill(os.getpid(), signal.SIGTERM)
        if seen != [signal.SIGTERM] or take() != 0:
            raise RuntimeError("CGen library changed the host signal disposition")
    finally:
        signal.signal(signal.SIGTERM, previous)
    poll_library = temp / f"libsignal_cgen_poll{suffix}"
    source = ROOT / "tests/qq/signal_library_poll.qq"
    built = subprocess.run(
        [str(compiler), "build", "-t", target, "-o", str(poll_library), str(source)],
        cwd=ROOT,
        env={**os.environ, "QQ_STD": str(ROOT / "std")},
        text=True,
        capture_output=True,
        check=False,
    )
    if built.returncode:
        raise RuntimeError(f"CGen signal poll library build failed\n{built.stdout}{built.stderr}")
    probe = ctypes.CDLL(str(poll_library)).signal_poll_probe
    probe.restype = ctypes.c_int64
    if probe() != 0:
        raise RuntimeError("CGen library signal stubs or ordinary poll failed")
    print("PASS CGen shared-library signal install is disabled")
    print("PASS CGen shared-library poll uses ordinary readiness routing")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    compiler = args.selfhost.resolve()
    cc = shutil.which("cc")
    if cc is None:
        raise RuntimeError("CGen signal check requires cc")
    with tempfile.TemporaryDirectory(prefix="qq-signal-cgen-") as raw:
        temp = Path(raw).resolve()
        binaries = [compile_fixture(compiler, source, temp, cc) for source in SOURCES]
        check_accept_platform_headers(temp)
        check_shared_runtime_source(temp)
        check_full_pipe_handler_errno(temp, cc)
        if sys.platform == "linux":
            check_stack(compiler, temp, cc)
        partial = (
            ROOT / "tests/qq/signal_cgen_install_only.qq",
            ROOT / "tests/qq/signal_cgen_take_only.qq",
        )
        partial_bins = [compile_fixture(compiler, source, temp, cc, strict=True) for source in partial]
        for binary in partial_bins:
            if subprocess.run([str(binary)], cwd=ROOT, check=False).returncode != 0:
                raise RuntimeError(f"{binary.name} partial signal fixture failed")
        print("PASS CGen install-only and take-only -Werror fixtures")
        check_accept_identity(temp, cc)
        check_accept_gate_cache(temp, cc)
        check_library(compiler, temp)
        if subprocess.run([str(binaries[0])], cwd=ROOT, check=False).returncode != 0:
            raise RuntimeError("signal-only CGen fixture failed")
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            run_signal(binaries[1], sig, "READY")
            run_signal(binaries[2], sig, "READY")
            print(f"PASS CGen {sig.name} poll and accept wake")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
