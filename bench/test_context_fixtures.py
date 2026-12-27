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
    from .test_stdlib_inline import ROOT, check
else:
    from test_stdlib_inline import ROOT, check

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


def check_deep_drop(compiler: Path, target: str) -> None:
    import resource

    def limit_guest_stack():
        _, hard = resource.getrlimit(resource.RLIMIT_STACK)
        stack = 512 * 1024
        if hard != resource.RLIM_INFINITY:
            stack = min(stack, hard)
        resource.setrlimit(resource.RLIMIT_STACK, (stack, hard))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    fixture = ROOT / "tests/qq/context_deep_drop.qq"
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_context_") as work:
        out = Path(work) / "deep_drop"
        command = ([compiler.resolve(), "run", "--release", "-t", target, fixture]
                   if target == "interp" else
                   [compiler.resolve(), "build", "--release", "-t", target,
                    "-o", out, fixture])
        build = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                               text=True, timeout=30, preexec_fn=limit_guest_stack
                               if target == "interp" else None)
        if build.returncode:
            raise ValueError(f"{compiler.name} {target} build/run failed\n"
                             f"{build.stdout}{build.stderr}")
        if target == "interp":
            return
        run = subprocess.run([out], capture_output=True, text=True, timeout=10,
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
        (args.qq, "Selfhost x86_64-linux", "x86_64-linux", False),
    )
    try:
        for compiler, label, target, strict in runs:
            count = check(compiler, target, strict, (SOURCE,), EXPECTED)
            print(f"PASS context {label} {count} cases", flush=True)
            if sys.platform.startswith("linux"):
                check_deep_drop(compiler, target)
                print(f"PASS context cleanup {label} on a 512 KiB stack", flush=True)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"FAIL context {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
