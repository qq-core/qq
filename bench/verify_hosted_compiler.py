"""Compare hosted compiler builds and exercise their emitted Linux programs."""

import subprocess

from direct_host import direct_runner, matches_target
from direct_linux import TARGETS, fixture_receipt
from verify_receipts import build_receipt, replay_receipt


COMPILER_TARGETS = {
    "x64": ("x86_64-windows", "x86_64-linux"),
    "a64": ("aarch64-linux", "aarch64"),
    "rv64": ("riscv64-linux",),
}
COMPILER_GROUPS = {
    name if release else f"{name}-dev": (targets, release)
    for name, targets in COMPILER_TARGETS.items()
    for release in (True, False)
}


def replay_compiler(qq, probe, root, target, output, env, release):
    source = root / "selfhost/src/main.qq"
    proof = replay_receipt(qq, probe, target, source, output, env, release=release, cwd=root)
    ordinary = output.with_name(output.name + "_ordinary")
    flags = ["--release"] if release else []
    cmd = [qq, "build", *flags, "-t", target, "-o", ordinary, source]
    subprocess.run(cmd, cwd=root, env=env, check=True, timeout=60)
    if ordinary.read_bytes() != output.read_bytes():
        raise ValueError(f"{target} {output} ordinary compiler build differs from verified output")
    return proof


def run_child(runner, child, source, release, root, env):
    cases = (([], 0, b"164\n", b""),)
    for arg, code, reason, line in (("bounds", 5, "bounds", 4), ("division", 16, "div0", 6)):
        site = f" ({reason}) at {source.name}:{line}" if release else ""
        cases += (([arg], 1, b"", f"qq trap 0x{code:02x}{site}\n".encode()),)
    for args, status, stdout, stderr in cases:
        result = subprocess.run([*runner, child, *args], cwd=root, env=env, capture_output=True, timeout=15)
        actual = result.returncode, result.stdout, result.stderr
        expected = status, stdout, stderr
        if actual != expected:
            raise ValueError(f"{child.name} {args} expected {expected!r}, got {actual!r}")
    return len(cases)


def check_linux_compiler(qq, probe, root, target, compiler, env, release):
    runner = direct_runner(target, root)
    if runner is None or not matches_target(compiler.read_bytes(), target):
        raise ValueError(f"{target} needs a runner and a matching Linux compiler image")
    source = root / "bench/verify_hosted_fixture.qq"
    reference = compiler.with_suffix(".reference")
    child = compiler.with_suffix(".child")
    expected = build_receipt(qq, probe, target, source, reference, env, release=release, cwd=root)
    flags = ["--release"] if release else []
    command = [*runner, compiler, "build", *flags, "-t", target, "--verify-output", "--receipt", "-",
               "-o", child, source]
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=30)
    if result.returncode or result.stderr:
        raise ValueError(f"{compiler.name} fixture build exit {result.returncode}, stderr {result.stderr!r}")
    receipt = fixture_receipt(result.stdout, child, target, release)
    differences = sorted(key for key in expected if receipt[key] != expected[key])
    if differences:
        raise ValueError(f"{compiler.name} fixture receipt differs from native receipt: {differences}")
    if child.read_bytes() != reference.read_bytes():
        raise ValueError(f"{compiler.name} fixture bytes differ from the native compiler output")
    return run_child(runner, child, source, release, root, env)


def run_compilers(group, qq, probe, root, tmp, env, *, run_linux):
    for name, (targets, release) in COMPILER_GROUPS.items():
        if group is not None and group != name:
            continue
        profile = "release" if release else "dev"
        for target in targets:
            compiler = tmp / f"{target}-{profile}"
            proof = replay_compiler(qq, probe, root, target, compiler, env, release)
            print(f"  PASS {target:15s} {profile:7s} compiler bytes match and receipt replay agrees "
                  f"({proof['verified_functions']} functions)")
            if run_linux and target in TARGETS:
                runs = check_linux_compiler(qq, probe, root, target, compiler, env, release)
                print(f"  PASS {target:15s} {profile:7s} ran compiler and matched child receipt, bytes and {runs} runs")
