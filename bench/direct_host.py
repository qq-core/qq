"""Select native runners and verify direct artifacts and program output."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
from typing import NamedTuple

if __package__:
    from .verify_receipts import check_receipt_schema, unique_fields, verified_wasm
else:
    from verify_receipts import check_receipt_schema, unique_fields, verified_wasm

SOURCE_FACTS = ("source_sha256", "bounds_proved", "bounds_retained", "reachable_trust_count", "reachable_extern_count")
LOADERS = {
    "x86_64-linux": "/lib64/ld-linux-x86-64.so.2",
    "aarch64-linux": "/lib/ld-linux-aarch64.so.1",
    "riscv64-linux": "/lib/ld-linux-riscv64-lp64d.so.1",
}


class QemuRunner(NamedTuple):
    wrapper: str

    @property
    def missing(self):
        return Path(self.wrapper + ".missing")


def missing_loader(target, runner, stderr, *, status=None, has_stdout=False):
    # A program can print the same message and exit with the same status as QEMU.
    if has_stdout or status not in (None, 255) or not stderr.startswith("qemu-"):
        return False
    # The tracker and the package can import the same runner under different module names.
    probe = getattr(runner, "missing", None)
    if not isinstance(probe, Path) or not isinstance(runner, tuple) or len(runner) != 1:
        return False
    target = canonical_target(target)
    if target not in LOADERS:
        return False
    tool = "qemu-" + target.partition("-")[0]
    names = (tool, tool + "-static")
    if Path(runner[0]).name not in names:
        return False
    try:
        if probe.read_bytes() != os.fsencode(LOADERS[target]):
            return False
    except FileNotFoundError:
        return False
    return any(stderr == f"{name}: Could not open '{LOADERS[target]}': No such file or directory\n"
               for name in names)


class MissingDependency(ImportError):
    """An optional host dependency is unavailable before a program can run."""


def direct_runner(target: str, root: Path, *, test_driver: bool = False) -> tuple[str, ...] | None:
    """Return an optional command prefix, with an empty tuple for native runs."""
    system = platform.system()
    machine = platform.machine().lower()
    x64 = machine in ("x86_64", "amd64")
    arm64 = machine in ("aarch64", "arm64")
    target = canonical_target(target)
    if target == "x86_64-windows":
        return () if system == "Windows" and x64 else None
    if target == "aarch64":
        return () if system == "Darwin" and arm64 else None
    if target == "x86_64-linux":
        if system == "Linux" and x64:
            return ()
        if system == "Linux":
            runner = shutil.which("qemu-x86_64") or shutil.which("qemu-x86_64-static")
            if runner:
                return (runner,)
        if test_driver:
            return None  # The compiler's Linux runner searches for QEMU only.
        blink = root / ".local" / "emu" / "bin" / "blink"
        return (str(blink),) if blink.is_file() and os.access(blink, os.X_OK) else None
    if system == "Linux" and target in ("aarch64-linux", "riscv64-linux"):
        arch = "riscv64" if target == "riscv64-linux" else "aarch64"
        if machine == arch or (arch == "aarch64" and arm64):
            return ()
        runner = shutil.which(f"qemu-{arch}") or shutil.which(f"qemu-{arch}-static")
        if runner:
            return (runner,)
    return None


def matches_target(data, target):
    # Check the artifact itself, independently of the compiler's target label.
    if target == "wasm32-wasi":
        return data[:8] == b"\0asm\x01\0\0\0"
    if len(data) < 64:
        return False
    if target == "x86_64-windows":
        pe = int.from_bytes(data[60:64], "little")
        return (data[:2] == b"MZ" and data[pe:pe + 6] == b"PE\0\0\x64\x86"
                and data[pe + 24:pe + 26] == b"\x0b\x02")
    if target == "aarch64":
        return data[:8] == b"\xcf\xfa\xed\xfe\x0c\0\0\x01" and int.from_bytes(data[12:16], "little") == 2
    machine = {"x86_64-linux": 62, "aarch64-linux": 183, "riscv64-linux": 243}
    return data[:7] == b"\x7fELF\x02\x01\x01" and int.from_bytes(data[18:20], "little") == machine[target]


def canonical_target(target):
    # Runner shorthands need the same spelling for the build, receipt and artifact check.
    names = {"x64-linux": "x86_64-linux", "a64-linux": "aarch64-linux",
             "rv64-linux": "riscv64-linux", "a64": "aarch64",
             "aarch64-darwin": "aarch64", "arm64": "aarch64", "macho": "aarch64", "fast": "aarch64",
             "x64-windows": "x86_64-windows", "pe": "x86_64-windows"}
    return names.get(target, target)


def source_facts(proof, reference, source, target):
    facts = {key: proof[key] for key in SOURCE_FACTS}
    if reference is not None and facts != reference:
        raise ValueError(f"{source} {target} source facts differ: {facts} vs {reference}")
    return facts


def verified_artifact(raw: str | bytes, binary: Path, target: str, release: bool) -> dict:
    if target in ("wasm32", "wasm32-wasi"):
        return verified_wasm(raw, binary, target, release)
    proof = json.loads(raw, object_pairs_hook=unique_fields)
    data = check_receipt_schema(proof, binary, target, True)
    if proof["release"] is not release:
        raise ValueError(f"{binary}: wrong receipt profile")
    # The raw RV32 division fixture has no executable header.
    if target != "riscv32-raw" and not matches_target(data, target):
        raise ValueError(f"{binary}: wrong artifact format or CPU for {target}")
    return proof


def build_verified(qq, target, source, binary, *flags, cwd=None, env=None, timeout=60):
    """Check a direct build's receipt before running or inspecting its output."""
    command = [qq, "build", *flags, "-t", target, "--verify-output", "--receipt", "-", "-o", binary, source]
    raw = subprocess.check_output(command, cwd=cwd, env=env, timeout=timeout)
    return verified_artifact(raw, binary, target, "--release" in flags or "--profile" in flags)


class OutputMismatch(RuntimeError):
    """Keep the complete error stream separate from the abbreviated display message."""

    def __init__(self, name, status, stdout, stderr):
        shown = repr(stderr) if len(stderr) <= 160 else f"{stderr[:80]!r} ... {stderr[-80:]!r}"
        super().__init__(f"{name}: exit {status}, stdout {stdout[:160]!r}, stderr {shown}")
        self.status = status
        self.has_stdout = bool(stdout)
        self.stderr = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr


def require_output(name, status, stdout, stderr, expected=b"", *, expected_status=0):
    if status != expected_status or stdout != expected or stderr:
        raise OutputMismatch(name, status, stdout, stderr)


def strace_can_trace(tool):
    try:
        with tempfile.TemporaryDirectory(prefix="qq-strace-probe-") as root:
            trace = Path(root) / "execve.log"
            p = subprocess.run([tool, "-f", "-e", "execve", "-s", "128", "-o", str(trace), "/bin/true"],
                               env={"PATH": "/usr/bin:/bin"}, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5)
            return p.returncode == 0 and trace.is_file() and 'execve("/bin/true"' in trace.read_text()
    except (OSError, subprocess.TimeoutExpired):
        return False


def early_status(proc):
    # A closed pipe can become readable just before the child's status is available.
    try:
        return proc.wait(timeout=0.1)
    except subprocess.TimeoutExpired:
        return None


def windows_stderr_matches(runner, actual: bytes, expected: bytes = b"") -> bool:
    if actual == expected:
        return True
    # Wine 9 can append one diagnostic per client during teardown.
    # Only complete lines after the exact program output are allowed.
    if not runner or not actual.startswith(expected) or (expected and not expected.endswith(b"\n")):
        return False
    import re

    line = rb"wine client error:[0-9a-f]+: sendmsg: Socket operation on non-socket\n"
    return re.fullmatch(rb"(?:" + line + rb")+", actual[len(expected):]) is not None


@contextmanager
def wine_drive(wine: Path, on_error):
    """Keep an initialized Wine prefix active for one sweep and report cleanup failures separately."""
    prefix = Path(os.environ.get("WINEPREFIX", Path.home() / ".wine"))
    drive = prefix / "drive_c"
    if not wine.is_file() or not os.access(wine, os.X_OK):
        raise ValueError("--wine requires a Wine executable")
    if not drive.is_dir() or (prefix / "dosdevices/z:").resolve() != Path("/"):
        raise ValueError("--wine requires an initialized WINEPREFIX with drive_c and Z: mapped to /")
    # A cold launch can leave background Wine services holding a test's output
    # pipes. Keep this prefix active across builds and check-only cases, with
    # stdin open until the sweep ends. Never stop a shared Wine server.
    # A bare cmd may start through start.exe. Hold the actual process so a
    # background launcher cannot outlive the command and hide lost readiness.
    command = [wine, r"C:\windows\system32\cmd.exe", "/d", "/q", "/c"]
    with tempfile.TemporaryFile() as log:
        try:
            hold = subprocess.Popen([*command, "set /p qq_wait="],
                                    stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        except OSError as e:
            raise ValueError(f"Wine startup failed: {e}") from e
        try:
            try:
                ready = subprocess.run([*command, "exit 0"], stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, timeout=90)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise ValueError(f"Wine startup failed: {e}") from e
            if ready.returncode or hold.poll() is not None:
                log.seek(0)
                raise ValueError(f"Wine startup failed: {log.read(400)!r}")
            yield drive
            if hold.poll() is not None:
                on_error(f"Wine helper exited during the run: {hold.returncode}")
        finally:
            hold.stdin.close()
            try:
                hold.wait(timeout=10)
            except subprocess.TimeoutExpired:
                hold.kill()
                hold.wait()
                on_error("Wine helper did not exit")
