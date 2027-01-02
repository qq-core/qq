"""Exercise the same stderr and status rules in the direct tracker and the runtime matrix."""
from functools import partial
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from tools import direct_burndown as tracker
from bench import direct_host as package_host
from direct_host import LOADERS, OutputMismatch, missing_loader


LOADER = "qemu-aarch64: Could not open '/lib/ld-linux-aarch64.so.1': No such file or directory"


def driver_checks(work, target, runner):
    source = work / "driver.qq"
    source.write_text('test "one": assert(true)\ntest "two": assert(true)\n', encoding="utf-8")
    path = Path(os.path.relpath(source, tracker.ROOT)).as_posix()
    line = LOADER + "\n"
    for stderr, status, matched in ((line * 2, 255, True), (line, 255, False), (line * 2, 7, False),
                                    (line * 2 + "extra", 255, False), (line + line.upper(), 255, False)):
        cases = [dict(file=path, name=name, ok=False, detail=f"exit={code}")
                 for name, code in (("one", 255), ("two", status))]
        payload = dict(target=target, release=True, backend_verified=True, verified_drivers=1,
                       total=2, passed=0, failed=2, cases=cases)
        response = CompletedProcess([], 1, json.dumps(payload).encode(), stderr.encode())
        report = tracker.Report("qq", work, {target: runner})
        with patch.object(tracker.subprocess, "run", return_value=response) as run:
            tracker.run_tests(report, target, "tests", [source], {})
            run.assert_called_once()
        expected = [("missing loader", LOADER) if matched else ("test failure", c["detail"]) for c in cases]
        if [(g["cluster"], g["detail"]) for g in report.gaps] != expected:
            raise AssertionError(report.gaps)


def loader_checks(work):
    target = "aarch64-linux"
    runner = tracker.direct_qemu.QemuRunner(str(work / "loader" / "qemu-aarch64"))
    runner.missing.parent.mkdir()
    line = LOADER + "\n"
    exact = OutputMismatch("guest", 255, b"", line.encode())

    def classify(error, arch=target, command=runner):
        return tracker.runtime_failure(error, "guest.qq", target=arch, runner=command)

    # A guest with the same output and status is still a program failure.
    if classify(exact) != "output/guest" or missing_loader(target, runner, line):
        raise AssertionError("no ELF evidence")
    runner.missing.write_bytes(LOADERS["riscv64-linux"].encode())
    if classify(exact) != "output/guest" or missing_loader(target, runner, line):
        raise AssertionError("wrong ELF interpreter")
    runner.missing.write_bytes(LOADERS[target].encode())
    if classify(exact) != "missing loader":
        raise AssertionError("missing interpreter")
    driver_checks(work, target, runner)
    for detect in (missing_loader, package_host.missing_loader):
        if not detect(target, runner, line, status=255) or detect(target, tuple(runner), line, status=255):
            raise AssertionError(detect.__module__)
    for status, out, err in ((7, "", line), (255, line, ""), (255, "text", line), (255, "", " " + line),
                             (255, "", line.replace("aarch64.so", "demo.so")), (255, "", line + "\n")):
        if classify(OutputMismatch("guest", status, out, err)) != "output/guest":
            raise AssertionError((status, out, err))
    if classify(exact, command=tuple(runner)) != "output/guest":
        raise AssertionError("runner name alone")
    if classify(exact, command=()) != "output/guest" or classify(exact, "riscv64-linux") != "output/guest":
        raise AssertionError("wrong runner")

    # An implicit target gives no evidence of the requested interpreter.
    profiles = (("default", ()), ("release", ("--release",)), ("explicit", ("-t", target)))
    case = tracker.matrix.Case("implicit", "runtime", "run", "pass", "main(): return", profiles=profiles)
    steps = [CompletedProcess([], 0, "", ""), CompletedProcess([], 255, "", line)]
    with patch("safety_matrix_eval._run_cmd", side_effect=steps * len(profiles)):
        result = tracker.matrix.eval_run("qq", case, "implicit.qq", str(work), {}, runner_override=runner)
    if result.summary != "default:rc=255, release:rc=255, explicit:loader":
        raise AssertionError(result)


def protocol():
    with TemporaryDirectory() as tmp:
        loader_checks(Path(tmp))
    parse = tracker.matrix._parse_trap
    trace = "qq trap 0x01 (assert)\r\n" + "  in f (demo (test).qq:3)\r\n" * 64 + "  ... (stack truncated)\r\n"
    if tracker.matrix._parse_trap(trace) != 1 or tracker.matrix._parse_trap(trace + "example\n") is not None:
        raise AssertionError("only a final stack trace explains a runtime trap")

    # An unterminated example may look like a path containing the final diagnostic.
    actual = "\x1eqq trap 0x01 (assert) at f.qq:7\n"
    for start in ("", "\x1e"):
        partial = start + "qq trap 0x05 (bounds) at partial"
        if parse(partial + actual, profile="direct", status=1, framed=True) != 1:
            raise AssertionError(partial)

    frame = "partial\x1eQQ_TRAP 65\n"
    for profile in ("native", "direct", "interp"):
        if parse(frame, profile=profile) != 65 or parse(frame, profile=profile, status=129) != 65:
            raise AssertionError(profile)
        for status in (0, 1, 7, 130, -1):
            if parse(frame, profile=profile, status=status) is not None:
                raise AssertionError((profile, status))
    for quote in ("error: qq trap 0x05", "  qq trap 0x05 (bounds)", "not a qq trap 0x05 (bounds)",
                  "saw qqc [interp]: trapped with code 0x05", "sample\rqq trap 0x05"):
        if parse(quote + "\n", status=1) is not None:
            raise AssertionError(quote)
    for text in ("qq trap 0x05 (bounds)", "qq trap 5 (bounds)", "qqc [interp]: trapped with code 0x05"):
        if parse("ordinary\x1e" + text + "\n", status=1) is not None:
            raise AssertionError(text)
    wasi = "qq trap 0x00000005\n"
    if parse(wasi, profile="wasm32-wasi", status=1) != 5 or parse(wasi, profile="direct", status=1) is not None:
        raise AssertionError(wasi)

    for profile, diagnostic in (
        ("direct", trace), ("direct", "qq trap 0x01\n"), ("native", "qq trap 0x1\r\n"),
        ("interp", "qq trap 1 (assert)\n"), ("interp", "qqc [interp]: trapped with code 0x01\n"),
        ("wasm32-wasi", "qq trap 0x00000001\n"),
    ):
        for length in (0, 1, 4095, 4096, 4097, 8192, 65537):
            prefix = "p" * length
            message = prefix + "\x1e" + diagnostic
            if parse(message, profile=profile, status=1, framed=True) != 1:
                raise AssertionError((profile, length))
            for quoted, status in ((prefix + "\n" + diagnostic, 1), (message, 7), (message + "extra", 1),
                                   (message.rstrip("\r\n") + "\r", 1), (message + diagnostic, 1)):
                if parse(quoted, profile=profile, status=status, framed=True) is not None:
                    raise AssertionError((profile, length, status, quoted[-70:]))


def unchecked(work, case):
    # A successful build without a receipt still has to produce a fresh image for this target.
    target = "riscv64-linux"
    report = tracker.Report("qq", work, {target: ()})
    wrong = (b"\x7fELF\2\1\1".ljust(18, b"\0") + b"\x3e\0").ljust(64, b"\0")

    def build(cmd, settings, **kwargs):
        if cmd[1] != "build":
            raise AssertionError(cmd)
        if cmd[-1].endswith("wrong.qq"):
            Path(cmd[-2]).write_bytes(wrong)
        return CompletedProcess(cmd, 0, "", "")

    stale = tracker.replace(case, name="stale", extra_files=((f"stale_{target}", "previous"),))
    cases = [stale, tracker.replace(case, name="missing"), tracker.replace(case, name="wrong")]
    with patch("safety_matrix_eval._run_cmd", side_effect=build) as run:
        tracker.run_matrix(report, cases, {}, str(work / "unchecked"))
    if run.call_count != 2 or report.result()["clusters"] != {"invalid build artifact": 3}:
        raise AssertionError(report.result())


def smoke(qq, work, source, target):
    child = dict(os.environ, QQ_STD=str(tracker.ROOT / "std"))
    # The interpreter includes the full source path in every frame.
    if os.name != "nt":
        path = work / "name\r\n\x1e.qq"
        path.write_text("trip(): assert(false)\nmain(): trip()\n", encoding="utf-8")
        case = tracker.matrix.Case("control", "runtime", "run", "trap:1", "",
                                   profiles=(("interp", ("-t", "interp")),))
        result = tracker.matrix.eval_run(qq, case, str(path), str(work), child)
        if not result.ok:
            raise AssertionError(result)
    # Each child shares its output stream with all other children and the compiler.
    source.write_text('const N=1test "legend": puts("error[verify-output]: bad branch at offset 0x4")\n'
                      'test "works": assert(N==1)\n', encoding="utf-8")
    report = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(report, target, "tests", [source], child)
    if report.counts[target + "/tests"] != {"total": 2, "passed": 2}:
        raise AssertionError(report.result())
    source.write_text(source.read_text(encoding="utf-8") + 'test "failed assertion": assert(false)\n'
                      'test "out of bounds":\n a byte[2]=[1,2]\n print_u(a[args_len()+2] as uint)\n'
                      'test "division":\n x=args_len()\n print_u(9/(x-x))\n', encoding="utf-8")
    tracker.run_tests(report, target, "tests", [source], child)
    if report.result()["clusters"] != {"trap/0x01": 1, "trap/0x05": 1, "trap/0x10": 1}:
        raise AssertionError(report.result())

    if any(gap["detail"].count("qq trap") != 1 for gap in report.gaps):
        raise AssertionError(report.gaps)
    prefix = ' io.eprint("' + "x" * 4096 + '")\n'
    source.write_text('import std/io\ntest "quoted":\n puts("error[verify-output]: bad branch")\n puts("' + "z" * 860 +
                      '")\n puts("timeout")\n' + prefix + ' assert(false)\n'
                      'test "message":\n eputs("not a qq trap 0x05 (bounds)")\n exit(1)\n'
                      'test "sample":\n puts("error[verify-output]: sample")\n exit(7)\n', encoding="utf-8")
    noisy = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(noisy, target, "tests", [source], child)
    expected = {"trap/0x01": 1, "test failure": 2}
    if noisy.result()["clusters"] != expected or "qq trap 0x01" not in noisy.gaps[0]["detail"]:
        raise AssertionError(noisy.result())

    # Quoted diagnostics and a non-trap exit must not outrank the real runtime trap.
    loud = 'main() uses io:\n puts("error[verify-output]: sample")\n puts("timeout")\n'
    code = 'import std/io\n' + loud + ' eputs("qq trap 0x05")\n' + prefix + ' assert(false)\n'
    missing = loud + ' puts("qq trap 0x05")\n'
    wrong_exit = loud + ' eputs("qq trap 0x05")\n exit(7)\n'
    quoted = loud + ' eputs("example")\n eputs("qq trap 0x05")\n exit(1)\n'
    decimal = loud + ' eputs("qq trap 5")\n exit(1)\n'
    carriage = loud + ' eputs("example\\rqq trap 0x05")\n exit(1)\n'
    short_hex = loud + ' eputs("qq trap 0x5")\n exit(1)\n'
    raw = loud + ' puts("\\x80")\n eputs("\\xff")\n assert(false)\n'
    trailing = loud + ' eputs("qq trap 0x05 (bounds) at demo.qq:1 trailing")\n exit(1)\n'
    example = f'main() uses io:\n eputs("{LOADER}")\n exit(255)\n'
    source.write_text(f'test "loader":\n puts("{LOADER}")\n exit(7)\n', encoding="utf-8")
    driver = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(driver, target, "tests", [source], child)
    if driver.result()["clusters"] != {"test failure": 1}:
        raise AssertionError(driver.result())
    oracle = partial(tracker.direct_programs.exercise, source, target)
    programs = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    for text in (code, missing, wrong_exit, quoted, short_hex, carriage, example):
        source.write_text(text, encoding="utf-8")
        tracker.run_binary(programs, target, "program", str(source), oracle, child)
    if programs.result()["clusters"] != {"trap/0x01": 1, "output/entry": 6}:
        raise AssertionError(programs.result())
    matrix = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    fixtures = (
        ("unexpected", "pass", code, "trap/0x01"),
        ("wrong", "trap:0x05", code, "trap/0x01"),
        ("matched", "trap:0x01", code, ""),
        ("raw", "trap:0x01", raw, ""),
        ("carriage", "trap:0x05", carriage, "safety runtime"),
        ("short_hex", "trap:0x05", short_hex, "safety runtime"),
        ("missing", "trap:0x05", missing, "safety runtime"),
        ("quoted", "trap:0x05", quoted, "safety runtime"),
        ("decimal", "trap:0x05", decimal, "safety runtime"),
        ("trailing", "trap:0x05", trailing, "safety runtime"),
        ("wrong_exit", "trap:0x05", wrong_exit, "trap exit status"),
        ("exit", "pass", wrong_exit, "safety runtime"),
        ("loader_example", "pass", example, "safety runtime"),
    )
    cases = [tracker.matrix.Case(name, "runtime", "run", want, text, tracker.matrix.ALL_RT_INTERP_PROFILES)
             for name, want, text, _ in fixtures]
    tracker.run_matrix(matrix, cases, child, str(work))
    expected = [(kind, name + suffix, cluster) for name, _, _, cluster in fixtures if cluster
                for kind, suffix in (("interp", ""), (target, " / dev"), (target, " / --release"))]
    if [(g["target"], g["name"], g["cluster"]) for g in matrix.gaps] != expected:
        raise AssertionError(matrix.result())
