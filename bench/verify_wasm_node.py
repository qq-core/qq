"""Build and run the verified Node Wasm artifact shared by the runtime tests."""

import json
import subprocess

from direct_host import build_verified, unique_fields
from direct_linux import ROOT, host_target
from verify_receipts import check_receipt_schema, replay_counts


TARGET = "wasm32"
LAUNCHER_SOURCE = """import wasm_node

main() uses io alloc mem:
 js=wasm_node.node_runner(os.argv(1),false)
 io.print(js.as_str())
"""


def build_launcher(qq, tmp, settings):
    source, launcher = tmp / "launcher.qq", tmp / "launcher"
    source.write_text(LAUNCHER_SOURCE, encoding="utf-8")
    # The compiler module must be first to resolve its package imports.
    module = ROOT / "selfhost/src/wasm_node.qq"
    target = host_target()
    if target is None:
        subprocess.run(
            [qq, "build", "--release", "-t", "native", "-O2", "-o", launcher, module, source],
            cwd=ROOT, env=settings, check=True, timeout=60,
        )
    else:
        build_verified(qq, target, source, launcher, "--release", module, cwd=ROOT, env=settings)
    return launcher


def verify_image(qq, probe, source, root, settings, release):
    checked, plain = root / "checked.wasm", root / "plain.wasm"
    flags = ["--release"] if release else []
    cmd = [qq, "build", *flags, "-t", TARGET, "--strict-borrows", source]
    data = subprocess.check_output(
        [*cmd, "--verify-output", "--receipt", "-", "-o", checked],
        cwd=ROOT, env=settings, timeout=30,
    )
    proof = json.loads(data, object_pairs_hook=unique_fields)
    check_receipt_schema(proof, checked, TARGET, True)
    if proof["release"] is not release:
        raise ValueError("receipt has the wrong build profile")
    replay_counts(probe, TARGET, checked, proof)
    subprocess.run([*cmd, "-o", plain], cwd=ROOT, env=settings, check=True, timeout=30)
    if checked.read_bytes() != plain.read_bytes():
        raise ValueError("--verify-output changed the artifact")
    return checked


def node_command(launcher, image, root, settings):
    script = root / "run.cjs"
    script.write_bytes(subprocess.check_output([launcher, image], cwd=root, env=settings, timeout=10))
    return ["node", script]
