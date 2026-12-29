#!/usr/bin/env python3
"""Check direct test discovery and reject inputs that change during a sweep."""

from argparse import ArgumentParser, Namespace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker


def signal_inputs(root, qq):
    programs = tracker.direct_programs
    terminal = Path("tests/qq/signal_accept_terminal_linux.qq")
    connect = Path("tests/qq/signal_connect_timeout_linux.qq")
    for target in tracker.TARGETS:
        for path in (terminal, connect):
            if programs.runnable(path, target) != target.endswith("-linux"):
                raise AssertionError((path, target))
            if not programs.runnable(path.parent / "nested" / path.name, target):
                raise AssertionError(("namesake", path, target))
    if sys.platform == "linux":
        if qq:
            # Prefer native execution on Arm and RISC-V hosts too.
            target = next((t for t in tracker.TARGETS if tracker.direct_runner(t, tracker.ROOT) == ()),
                          "x86_64-linux")
            args = Namespace(bin=qq.resolve(), target=[target], std=tracker.ROOT / "std", wine=None,
                             suite=["tests"], dev=False, filter=[terminal.name, connect.name])
            result = tracker.analyze(args)
            counts = {f"{target}/test program {key}": {"total": 2, "passed": 2} for key in ("builds", "runs")}
            if result["gaps"] or result["blocked"] or result["build_only"] or result["counts"] != counts:
                raise AssertionError(result)
        # Even a zero exit must keep both report streams clean.
        noise = 'import sys\nprint("extra-out")\nprint("extra-err", file=sys.stderr)'
        try:
            programs.exercise(terminal, "x86_64-linux", [sys.executable, "-c", noise], root)
        except RuntimeError as error:
            if "extra-out" not in str(error) or "extra-err" not in str(error):
                raise
        else:
            raise AssertionError("accepted extra signal output")
    # Neither extra bytes nor a clock reading outside the process lifetime are valid.
    for out in (b"249\n", b"0250\n", b"250\r\n", b"250\n\n", b"301\n"):
        try:
            programs.signals.connect_elapsed("control", 0, out, b"", 300)
        except RuntimeError:
            continue
        raise AssertionError(out)


def reject_edit(root, name):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    args = Namespace(bin=Path(sys.executable), wine=None, std=root / "std", dev=False,
                     target=["x86_64-linux"], suite=["tests"], filter=[])

    def change(_args, _report):
        path.write_bytes(b"\n")

    with patch.object(tracker, "ROOT", root), patch.object(tracker, "sweep", change), \
            patch.object(tracker, "direct_runner", return_value=()):
        try:
            tracker.analyze(args)
        except ValueError as error:
            if "source inventory changed during the run" not in str(error):
                raise AssertionError(f"{name}: {error}") from error
        else:
            raise AssertionError(f"accepted a change to {name}")


def compiler_inputs(root):
    src = root / "selfhost"
    src.mkdir()
    (src / "case.qq").write_bytes(b'test r##"title "# and "quotes"\nraw\\n"##: assert(false)\n')
    (src / "literal.qq").write_bytes(b'text() str: r##"quote "# test "decoy" text"##\n')
    # Without a runner every selected title appears in the blocked list.
    target = "x86_64-linux"
    report = tracker.Report("qq", root / "std", {target: None})
    args = Namespace(std=report.sdk, suite=["compiler-tests"], filter=[])
    with patch.object(tracker, "ROOT", root):
        tracker.sweep(args, report)
    cases = report.blocked.get(target + "/compiler-tests", [])
    if [case["name"] for case in cases] != ['selfhost/case.qq / title "# and "quotes"\nraw\\n']:
        raise AssertionError(report.result())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        signal_inputs(Path(tmp), args.qq)
        compiler_inputs(Path(tmp))
        for name in ("bench/test_reactor.py", "bench/stdlib_cases/fs_path_time.py",
                     "tools/direct_programs.py"):
            reject_edit(Path(tmp), name)
    print("PASS direct compiler test selection and runner input checks")


if __name__ == "__main__":
    main()
