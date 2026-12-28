"""Build direct Linux fixtures and wait for their signal handlers."""
from contextlib import contextmanager
import json
from pathlib import Path
import select
import subprocess
import time

from direct_host import canonical_target, direct_runner, matches_target, source_facts, unique_fields
from verify_receipts import check_receipt_schema

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux")


def fixture_receipt(raw, binary, target, release):
    proof = json.loads(raw, object_pairs_hook=unique_fields)
    check_receipt_schema(proof, binary, target, True)
    if proof["release"] is not release:
        raise ValueError(f"{binary}: wrong receipt profile")
    # The raw RV32 division fixture has no executable header.
    if target != "riscv32-raw" and not matches_target(binary.read_bytes(), target):
        raise ValueError(f"{binary}: wrong executable format or CPU for {target}")
    return proof


def check_release(raw, binary, target, source, references):
    proof = fixture_receipt(raw, binary, target, True)
    references[source] = source_facts(proof, references.get(source), source, target)


def programs(qq, directory, cases, targets=TARGETS, *, a64_cpu=None):
    directory = directory.resolve()
    references = {}
    for requested in targets:
        target = canonical_target(requested)
        runner = direct_runner(target, ROOT)
        if runner is None:
            raise RuntimeError(f"no runner available for {target}")
        if runner and target == "aarch64-linux" and a64_cpu:
            runner = (*runner, "-cpu", a64_cpu)
        output = directory / requested
        output.mkdir()
        for case in cases:
            binary = output / case
            source = ROOT / "tests/qq" / f"{case}.qq"
            result = subprocess.run(
                [qq, "build", "--release", "--verify-output", "--receipt", "-", "-t", target, "-o", binary, source],
                cwd=ROOT, check=True, stdout=subprocess.PIPE, timeout=30,
            )
            check_release(result.stdout, binary, target, source, references)
            yield (*runner, str(binary))


def wait_ready(pipe, marker=b"READY\n"):
    # A partial marker must not turn the setup deadline into a blocking readline.
    deadline = time.monotonic() + 5
    seen = b""
    while len(seen) < len(marker):
        timeout = deadline - time.monotonic()
        if timeout <= 0 or not select.select([pipe], [], [], timeout)[0]:
            raise RuntimeError(f"readiness timed out with stdout {seen!r}")
        chunk = pipe.read1(len(marker) - len(seen))
        if not chunk:
            raise RuntimeError(f"stdout closed before READY with {seen!r}")
        seen += chunk
        if not marker.startswith(seen):
            raise RuntimeError(f"unexpected readiness output {seen!r}")


@contextmanager
def started(command, *, marker=b"READY\n", **options):
    with subprocess.Popen(command, stdout=subprocess.PIPE, **options) as proc:
        try:
            try:
                wait_ready(proc.stdout, marker)
            except RuntimeError as error:
                try:
                    status = f"exit {proc.wait(timeout=0.1)}"
                except subprocess.TimeoutExpired:
                    status = "process still running"
                raise RuntimeError(f"{error} ({status}) for {command}") from error
            status = proc.poll()
            if status is not None:
                raise RuntimeError(f"process exited {status} after READY for {command}")
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()
