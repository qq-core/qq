#!/usr/bin/env python3
"""Check Linux RV64 direct trap diagnostics and release output parity."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess

from direct_host import direct_runner
from verify_receipts import build_probe, build_receipt

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("riscv64-linux",)
MAX_U64 = 18_446_744_073_709_551_615

BOUNDS = """leaf(xs const []uint, i uint) uint:
 if i == 3:
  return xs[i]
 xs[i]
outer(xs const []uint, i uint) uint:
 leaf(xs, i) + 1
main() uses io:
 xs = [7, 11, 13]
 n = args_len()
 if n == 1: print_u(outer(xs, 18_446_744_073_709_551_615))
 else:
  if n == 2: print_u(outer(xs, 3))
  else: print_u(outer(xs, 2))
"""

RECURSIVE = """boom(n uint) uint:
 if n == 0: assert(false)
 boom(n - 1) + 1
main() uint: boom(80)
"""

CALLBACK = """inc(x uint) uint: x + 1
bad(x uint) uint:
 if x == 0: assert(false)
 x + 1
dispatch(f fn(uint) uint, x uint) uint: f(x)
main() uses io:
 n = args_len()
 if n == 1: print_u(dispatch(inc, 0))
 else: print_u(dispatch(bad, 0))
"""

CLEANUP = """struct Item: a uint
Item.close():
 assert(a == 99)
consume(n uint) uint:
 m = Item{n}
 m.a + 7
main() uses io:
 print_u(consume(args_len()))
"""

CONTRACT = """safe_div(a, b uint) uint req b > 0:
 a / b
main() uses io:
 print_u(safe_div(9, 0))
"""

SLICE = """main() uses io:
 a = [1, 2, 3]
 b = a[2..1]
 print_u(b.len)
"""


def compiler_env():
    return dict(os.environ, QQ_STD=str(ROOT / "std"))


def run(cmd: list[str | Path], *, cwd: Path = ROOT, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(arg) for arg in cmd], cwd=cwd, env=compiler_env(), capture_output=True,
                          text=True, timeout=timeout)


def check_bounds(stderr: str, basename: str, line: int, call_line: int, index: int) -> None:
    expected = (
        "qq trap 0x05 (bounds)\n"
        f"  index {index} >= len 3\n"
        f"  in leaf ({basename}:{line})\n"
        f"  in outer ({basename}:6)\n"
        f"  in main ({basename}:{call_line})\n"
    )
    assert stderr == expected, f"expected:\n{expected}actual:\n{stderr}"


def build_pair(qq: Path, probe: Path, source: Path, target: str, out_dir: Path) -> tuple[Path, Path, Path]:
    plain = out_dir / f"{source.stem}-{target}-release"
    debug = out_dir / f"{source.stem}-{target}-g"
    verified = out_dir / f"{source.stem}-{target}-debug-verified"
    release_debug = out_dir / f"{source.stem}-{target}-release-g"
    release_verified = out_dir / f"{source.stem}-{target}-release-debug-verified"
    base = [qq, "build", "-t", target, "-o"]
    for dest, flags in ((plain, ["--release"]), (debug, ["-g"]), (release_debug, ["--release", "-g"])):
        result = run([*base, dest, *flags, source])
        assert result.returncode == 0, f"{target} build {flags} failed\n{result.stderr}"
    for ordinary, checked, release in ((debug, verified, False), (release_debug, release_verified, True)):
        build_receipt(qq, probe, target, source, checked, compiler_env(), release=release, debug=True, cwd=ROOT)
        image = checked.read_bytes()
        assert image == ordinary.read_bytes(), f"{target} debug and verified output differ for release={release}"
        assert bytes(source.parent) not in image, "source directory leaked into RV64 debug binary"
    return plain, verified, release_verified


def required_runner(target: str) -> tuple[str, ...]:
    runner = direct_runner(target, ROOT)
    assert runner is not None, f"no native or QEMU-user runner available for {target}"
    return runner


def run_binary(runner: tuple[str, ...], binary: Path, args: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    return run([*runner, binary, *args])


def check_bounds_fixture(qq: Path, probe: Path, proof_dir: Path, runners: dict[str, tuple[str, ...]]) -> None:
    source = proof_dir / "rv64_bounds.qq"
    source.write_text(BOUNDS)
    builds = {target: build_pair(qq, probe, source, target, proof_dir) for target in TARGETS}
    names = source.name
    debug_results = {}
    for target in TARGETS:
        runner = runners[target]
        plain, debug, release_debug = builds[target]
        for args, index, trap_line, call_line in (
            ((), MAX_U64, 4, 10),
            (("one",), 3, 3, 12),
        ):
            compact = run_binary(runner, plain, args)
            expected = f"qq trap 0x05 (bounds) at {source.name}:{trap_line}\n"
            assert (compact.returncode, compact.stdout, compact.stderr) == (1, "", expected), compact
            detailed = run_binary(runner, debug, args)
            assert detailed.returncode == 1, detailed
            check_bounds(detailed.stderr, names, trap_line, call_line, index)
            release_detailed = run_binary(runner, release_debug, args)
            assert release_detailed.returncode == 1, release_detailed
            check_bounds(release_detailed.stderr, names, trap_line, call_line, index)
            debug_results[(target, args)] = detailed.stderr
        safe = run_binary(runner, plain, ("one", "two"))
        assert safe.returncode == 0 and safe.stdout == "14\n" and safe.stderr == "", safe


def check_recursive_fixture(qq: Path, probe: Path, proof_dir: Path, runners: dict[str, tuple[str, ...]]) -> None:
    source = proof_dir / "rv64_recursive.qq"
    source.write_text(RECURSIVE)
    builds = {target: build_pair(qq, probe, source, target, proof_dir) for target in TARGETS}
    for target in TARGETS:
        runner = runners[target]
        plain, debug, release_debug = builds[target]
        compact = run_binary(runner, plain)
        expected = f"qq trap 0x01 (assert) at {source.name}:2\n"
        assert (compact.returncode, compact.stdout, compact.stderr) == (1, "", expected), compact
        expected = (
            "qq trap 0x01 (assert)\n"
            "  in boom (rv64_recursive.qq:2)\n"
            + "  in boom (rv64_recursive.qq:3)\n" * 63
            + "  ... (stack truncated)\n"
        )
        for binary in (debug, release_debug):
            detailed = run_binary(runner, binary)
            assert (detailed.returncode, detailed.stdout, detailed.stderr) == (1, "", expected), detailed


def check_callback_fixture(qq: Path, probe: Path, proof_dir: Path, runner: tuple[str, ...]) -> None:
    source = proof_dir / "rv64_callback.qq"
    source.write_text(CALLBACK)
    _plain, debug, release_debug = build_pair(qq, probe, source, TARGETS[0], proof_dir)
    safe = run_binary(runner, debug)
    assert safe.returncode == 0 and safe.stdout == "1\n" and safe.stderr == "", safe
    trapped = run_binary(runner, debug, ("x",))
    expected = (
        "qq trap 0x01 (assert)\n"
        "  in bad (rv64_callback.qq:3)\n"
        "  in dispatch (rv64_callback.qq:5)\n"
        "  in main (rv64_callback.qq:9)\n"
    )
    assert trapped.returncode == 1 and trapped.stderr == expected, trapped
    release = run_binary(runner, release_debug, ("x",))
    assert release.returncode == 1 and release.stderr == expected, release


def check_cleanup_fixture(qq: Path, probe: Path, proof_dir: Path, runner: tuple[str, ...]) -> None:
    source = proof_dir / "rv64_cleanup.qq"
    source.write_text(CLEANUP)
    _plain, debug, release_debug = build_pair(qq, probe, source, TARGETS[0], proof_dir)
    trapped = run_binary(runner, debug)
    expected = (
        "qq trap 0x01 (assert)\n"
        "  in Item.close (rv64_cleanup.qq:3)\n"
        "  in consume (rv64_cleanup.qq:6)\n"
        "  in main (rv64_cleanup.qq:8)\n"
    )
    assert trapped.returncode == 1 and trapped.stderr == expected, trapped
    release = run_binary(runner, release_debug)
    assert release.returncode == 1 and release.stderr == expected, release


def check_contract_fixture(qq: Path, probe: Path, proof_dir: Path, runner: tuple[str, ...]) -> None:
    source = proof_dir / "rv64_contract.qq"
    source.write_text(CONTRACT)
    _plain, debug, release_debug = build_pair(qq, probe, source, TARGETS[0], proof_dir)
    trapped = run_binary(runner, debug)
    expected = (
        "qq trap 0x02 (req)\n"
        "  in safe_div (rv64_contract.qq:1)\n"
        "  in main (rv64_contract.qq:4)\n"
    )
    assert trapped.returncode == 1 and trapped.stderr == expected, trapped
    release = run_binary(runner, release_debug)
    assert release.returncode == 1 and release.stderr == expected, release


def check_slice_fixture(qq: Path, probe: Path, proof_dir: Path, runner: tuple[str, ...]) -> None:
    source = proof_dir / "rv64_slice.qq"
    source.write_text(SLICE)
    _plain, debug, release_debug = build_pair(qq, probe, source, TARGETS[0], proof_dir)
    trapped = run_binary(runner, debug)
    expected = (
        "qq trap 0x05 (bounds)\n"
        "  lo 2 > hi 1\n"
        "  in main (rv64_slice.qq:3)\n"
    )
    assert trapped.returncode == 1 and trapped.stderr == expected, trapped
    release = run_binary(runner, release_debug)
    assert release.returncode == 1 and release.stderr == expected, release


def check_old_compiler(old_qq: Path, proof_dir: Path, runner: tuple[str, ...]) -> None:
    source = proof_dir / "rv64_bounds.qq"
    old_bin = proof_dir / "rv64_bounds-old-riscv64-linux-debug"
    result = run([old_qq, "build", "-t", "riscv64-linux", "-g", "-o", old_bin, source])
    assert result.returncode == 0, f"old compiler build failed\n{result.stderr}"
    old = run_binary(runner, old_bin)
    assert old.returncode == 1, old
    assert old.stderr == "qq trap 0x05\n", (
        "baseline compiler unexpectedly emitted detailed RV64 diagnostics\n" + old.stderr
    )
    new_bin = proof_dir / "rv64_bounds-riscv64-linux-debug-verified"
    new = run_binary(runner, new_bin)
    assert new.returncode == 1 and "rv64_bounds.qq:4" in new.stderr, new
    print("PASS old compiler compact-trap failure, new compiler source-location success")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--old-qq", type=Path,
                        help="optional baseline compiler used to demonstrate the missing RV64 diagnostics")
    parser.add_argument("--proof-dir", type=Path, default=ROOT / ".proof" / "rv64_traps")
    args = parser.parse_args()
    if not __debug__:
        parser.error("receipt checks require Python assertions")
    qq = args.qq.resolve()
    proof_dir = args.proof_dir.resolve()
    proof_dir.mkdir(parents=True, exist_ok=True)
    runners = {target: required_runner(target) for target in TARGETS}
    probe = build_probe(qq, ROOT, proof_dir, compiler_env(), direct=direct_runner("x86_64-linux", ROOT) == ())
    check_bounds_fixture(qq, probe, proof_dir, runners)
    print("PASS RV64 bounds values, source sites, release output, and debug-build identity")
    check_recursive_fixture(qq, probe, proof_dir, runners)
    print("PASS RV64 recursive trap output, 64-frame limit, and exact truncation marker")
    runner = runners[TARGETS[0]]
    check_callback_fixture(qq, probe, proof_dir, runner)
    print("PASS RV64 indirect-call target preservation, caller sites, and debug return path")
    check_cleanup_fixture(qq, probe, proof_dir, runner)
    print("PASS RV64 implicit cleanup call source locations")
    check_contract_fixture(qq, probe, proof_dir, runner)
    print("PASS RV64 contract expression source location")
    check_slice_fixture(qq, probe, proof_dir, runner)
    print("PASS RV64 slice bounds operand detail and source location")
    print("PASS RV64 debug verification receipts in dev and release")
    if args.old_qq:
        check_old_compiler(args.old_qq.resolve(), proof_dir, runners["riscv64-linux"])


if __name__ == "__main__":
    main()
