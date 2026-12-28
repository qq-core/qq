#!/usr/bin/env python3
"""Check context cancellation and deadlines on both compiler generations."""
import argparse
from collections import Counter
import json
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
    "cancel only notifies descendants",
))

CANCEL = "tests/qq/context_no_alloc.qq"
CHANNELS = """import std/sync
struct Watch: queue sync.Chan<byte>, count uint
Watch.signal() uses sync: _=queue.try_send(1)
Watch.set_count() uses sync:
 _=queue.try_send(1)
 count++
struct Chan<T>: value T
Chan<T>.try_send(v T) bool:
 value=v
 true
probe(w const *Watch, local const *Chan<byte>) uses sync:
 w.signal()
 w.set_count()
 _=local.try_send(1)
"""


GUARD = """import std/par
struct Payload: value uint
Payload.bump(): value++
struct Holder: hub par.SharedLock<Payload>
Holder.notify() uses sync:
 g=hub.lock()
 g.close()
 hub.wake_all()
Holder.bump() uses sync:
 g=hub.lock()
 g.as_mut().bump()
 g.close()
notify(w const *Holder) uses sync: w.notify()
bump(w const *Holder) uses sync: w.bump()
main() uses alloc sync:
 w=Holder{hub=par.shared_lock(Payload{1})}
 notify(&w)
 bump(&w)
 assert(w.hub.get().value==2)
"""

CONST_HANDLE = """import std/par
struct Holder: lock par.SharedLock<uint>,version uint
Holder.change() uses sync:
 g=lock.lock()
 g.close()
 version++
invalid(w const *Holder) uses alloc sync:
 w.change()
 w.lock.close()
"""

GUARD_LOAN = """import std/par
view_after_close(h par.SharedLock<uint>) uint uses sync alloc:
 g=h.lock()
 p=g.as_mut()
 g.close()
 *p
"""


def cutover_check(compiler: Path, source: str, cwd: Path,
                  expected: list[tuple[str, int, int]]) -> dict:
    result = subprocess.run(
        [compiler.resolve(), "check", "--no-cache", "--json", "--safety-cfg-cutover", source],
        cwd=cwd, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True, text=True, timeout=30,
    )
    report = json.loads(result.stdout)
    marker = report.get("safety_cfg_cutover", {})
    found = [(error["code"], error["line"], error["col"]) for error in report.get("errors", [])]
    accepted = not expected
    frontend_ok = all(code != "E114" for code, _, _ in expected)
    if (result.returncode != int(not accepted) or result.stderr or found != expected
            or report.get("ok") is not accepted or marker.get("frontend_ok") is not frontend_ok
            or marker.get("legacy_safety_runs") != 0 or not marker.get("complete")
            or not marker.get("summaries_converged") or (frontend_ok and not marker.get("fns_checked"))):
        raise ValueError(f"{compiler.name} cutover {source} produced {result.stdout}{result.stderr}")
    return report


def check_cancel_const(compilers: tuple[Path, Path]) -> None:
    for compiler in compilers:
        result = subprocess.run(
            [compiler.resolve(), "check", "--no-cache", "--json", CANCEL],
            cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode or result.stderr or json.loads(result.stdout).get("ok") is not True:
            raise ValueError(f"{compiler.name} ordinary check failed for {CANCEL}\n"
                             f"{result.stdout}{result.stderr}")
    controls = (
        ("channels.qq", CHANNELS, [("E114", 13, 2), ("E114", 14, 4)]),
        ("guard.qq", GUARD, []),
        ("const_handle.qq", CONST_HANDLE, [("E114", 8, 2), ("E114", 9, 2)]),
        ("guard_loan.qq", GUARD_LOAN, [("E130", 6, 3)]),
    )
    with tempfile.TemporaryDirectory(prefix="qq_context_const_") as work:
        folder = Path(work)
        context = [cutover_check(compiler, CANCEL, ROOT, []) for compiler in compilers]
        if context[0] != context[1]:
            raise ValueError(f"Stage 0 and Selfhost cutover reports differ for {CANCEL}")
        for name, source, expected in controls:
            (folder / name).write_text(source, encoding="utf-8")
            paired = [cutover_check(compiler, name, folder, expected) for compiler in compilers]
            if paired[0] != paired[1]:
                raise ValueError(f"Stage 0 and Selfhost cutover reports differ for {name}")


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
        check_cancel_const((args.qqc, args.qq))
        print("PASS context cancellation, channel const checks and SharedLock guards on both compilers", flush=True)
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
