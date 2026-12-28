"""Compare verified and ordinary builds of a web bundle."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from direct_host import unique_fields
from verify_receipts import check_receipt_schema, replay_counts

ROOT = Path(__file__).resolve().parents[1]
CORE = {"app.wasm", "qq_web.js", "index.html"}
BINDINGS = {"app.abi.json", "app.mjs", "app.d.mts", "app.d.ts"}


@contextmanager
def bundle_workspace(prefix):
    with TemporaryDirectory(prefix=prefix) as temp:
        work = Path(temp)
        if os.name == "posix":
            physical = work / "bundles"
            physical.mkdir()
            linked = work / "linked output"
            linked.symlink_to(physical, target_is_directory=True)
            work = linked
        yield work


def bundle_files(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def check_bundles(qq, probe, source, app, plain, settings, release, *, exports=()):
    # The bundle writer opens each output directory component without following symlinks.
    app, plain = app.resolve(), plain.resolve()
    command = [qq, "build", "-t", "web", "--strict-borrows"]
    for name in exports:
        command.extend(("--export", name))
    if release:
        command.append("--release")
    command.append(source)
    checked = [*command, "--verify-output", "--receipt", "-", "-o", app]
    raw = subprocess.check_output(checked, cwd=ROOT, env=settings, timeout=60)
    proof = json.loads(raw, object_pairs_hook=unique_fields)
    wasm = app / "app.wasm"
    check_receipt_schema(proof, wasm, "web", True)
    if proof["release"] is not release:
        raise ValueError(f"incorrect web bundle profile for {app.name}")
    replay_counts(probe, "web", wasm, proof)
    subprocess.run([*command, "-o", plain], cwd=ROOT, env=settings, check=True, timeout=60)
    checked_files, plain_files = bundle_files(app), bundle_files(plain)
    required = CORE | BINDINGS if exports else CORE
    if missing := required - checked_files.keys():
        raise ValueError(f"web bundle is missing {sorted(missing)}")
    for member in sorted(checked_files.keys() | plain_files.keys()):
        if checked_files.get(member) != plain_files.get(member):
            raise ValueError(f"--verify-output changed web bundle member {member}")
    print(f"PASS {app.name} {len(checked_files)} web bundle members and verifier counts", flush=True)
    return proof["source_sha256"]
