#!/usr/bin/env python3
"""Check context cancellation and deadlines on both compiler generations."""
import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from .direct_host import direct_runner, verified_artifact
    from .test_stdlib_inline import ROOT, check, check_linux
else:
    from direct_host import direct_runner, verified_artifact
    from test_stdlib_inline import ROOT, check, check_linux

SOURCE = "std/context.qq"
EXPECTED = Counter((SOURCE, name) for name in (
    "contexts support shared reads across workers",
    "shared cancellation wakes a worker",
    "shared cancellation wakes all waiters",
    "ancestor cancellation wakes a child waiter",
    "deep context chains retain cancellation ancestors",
    "background, earliest deadline, and timeout saturation",
    "cancellation notifies only live watch slots after reuse",
))


def check_deep_drop(compiler: Path, target: str, runner: tuple[str, ...] = ()) -> None:
    import resource

    stack = 512 * 1024

    def limit_guest_stack():
        if not runner:
            _, hard = resource.getrlimit(resource.RLIMIT_STACK)
            limit = stack if hard == resource.RLIM_INFINITY else min(stack, hard)
            resource.setrlimit(resource.RLIMIT_STACK, (limit, hard))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    fixture = ROOT / "tests/qq/context_deep_drop.qq"
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_context_") as work:
        out = Path(work).resolve() / "deep_drop"
        command = ([compiler.resolve(), "run", "--release", "--strict-borrows", "-t", target, fixture]
                   if target == "interp" else
                   [compiler.resolve(), "build", "--release", "-t", target,
                    "-o", out, fixture])
        direct = target.endswith("-linux")
        if direct:
            command.extend(("--verify-output", "--receipt", "-"))
        build = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                               text=True, timeout=30, preexec_fn=limit_guest_stack
                               if target == "interp" else None)
        if build.returncode or build.stderr or (target == "interp" and build.stdout):
            raise ValueError(f"{compiler.name} {target} build/run failed\n"
                             f"{build.stdout}{build.stderr}")
        if target == "interp":
            return
        if direct:
            verified_artifact(build.stdout, out, target, True)
        # Set the guest stack size independently of QEMU's own stack.
        command = [*runner, "-s", str(stack), out] if runner else [out]
        run = subprocess.run(command, capture_output=True, text=True, timeout=10,
                             preexec_fn=limit_guest_stack)
        if run.returncode or run.stdout or run.stderr:
            raise ValueError(f"{compiler.name} {target} deep cleanup exited {run.returncode}\n"
                             f"{run.stdout}{run.stderr}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    runs = (
        (args.qqc, "Stage 0 native", "native", False),
        (args.qq, "Selfhost native/C11", "native", False),
        (args.qq, "Selfhost strict interp", "interp", True),
    )
    try:
        for compiler, label, target, strict in runs:
            count = check(compiler, target, strict, (SOURCE,), EXPECTED)
            print(f"PASS context {label} {count} cases", flush=True)
            if sys.platform.startswith("linux"):
                check_deep_drop(compiler, target)
                print(f"PASS context cleanup {label} on a 512 KiB stack", flush=True)
        check_linux(args.qq, "context cases", (SOURCE,), EXPECTED)
        if sys.platform.startswith("linux"):
            for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
                runner = direct_runner(target, ROOT, test_driver=True)
                if runner is None:
                    print(f"SKIP bounded stack {target} without native execution or explicit QEMU", flush=True)
                    continue
                check_deep_drop(args.qq, target, runner)
                print(f"PASS verified context cleanup {target} on a 512 KiB stack", flush=True)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"FAIL context {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
