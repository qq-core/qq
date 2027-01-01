"""Exercise gzip comparison admission and canonical builds without timing."""

from contextlib import redirect_stderr, redirect_stdout
import gzip
import hashlib
from io import StringIO
from itertools import product
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps import flagship
from apps.gzip import run
from apps.gzip.report import replay
from apps.gzip.test_report import recorded


class Comparison(unittest.TestCase):
    def test_quiet_marker_stops_before_preparation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pause, report = root / "hold", root / "report.json"
            pause.touch()
            for path in (pause, pause / "hold"):
                args = ["run.py", "--qq-bin", sys.executable, "--json", str(report), "--pause-file", str(path)]
                with (patch.object(sys, "argv", args), patch.object(run.tempfile, "mkdtemp") as prepare,
                      redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors):
                    self.assertEqual(run.main(), 75)
                prepare.assert_not_called()
                self.assertFalse(report.exists())
                self.assertEqual(output.getvalue(), "")
                self.assertIn(str(path), errors.getvalue())

    def test_reference_identity_before_archive_creation_and_on_replay(self):
        alternate = "pigz 2.8"
        with TemporaryDirectory() as directory:
            args = ["run.py", "--qq-bin", sys.executable, "--decode"]
            with (patch.object(sys, "argv", args), patch.object(run.shutil, "which", return_value=sys.executable),
                  patch.object(run.tempfile, "mkdtemp", return_value=directory),
                  patch.object(run.subprocess, "check_output", return_value=alternate + "\n"),
                  patch.object(run, "build_qq") as build, redirect_stderr(StringIO()) as errors):
                self.assertEqual(run.main(), 1)
            build.assert_not_called()
            self.assertIn("expected GNU gzip", errors.getvalue())
        report = recorded(schema=2)
        replay(report)
        for version in (alternate, "gzip 1.13\nother", None):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "expected GNU gzip"):
                report["tools"]["gzip"] = version
                replay(report)
        del report["tools"]
        replay(report)
        report["schema"] = 3
        with self.assertRaisesRegex(ValueError, "tool versions"):
            replay(report)

    def test_only_archives_generated_for_the_run_have_a_level(self):
        for path, generated in (("/reference.gz", True), ("/inputs/reference.gz", False), ("/archive", False)):
            data = recorded(schema=2)
            source = data["timed_input"]["path"]
            data["timed_input"]["path"] = path
            for job in data["programs"].values():
                job["argv"][job["argv"].index(source)] = path
            for level in (None, 1, 6, 9):
                with self.subTest(path=path, level=level):
                    data["level"] = level
                    if generated == (level is not None):
                        replay(data)
                    else:
                        with self.assertRaisesRegex(ValueError, "archive level"):
                            replay(data)

    def test_decode_archive_evidence(self):
        report = recorded(schema=2)
        timed = report["timed_input"]
        timed.update(members=2, encoder_argv=None)
        replay(report)
        for count in (0, True, timed["bytes"] // 20 + 1):
            timed["members"] = count
            with self.assertRaisesRegex(ValueError, "member count|too small"):
                replay(report)
        timed["members"] = 2
        name = timed["path"]
        timed["path"] = "/reference.gz"
        for job in report["programs"].values():
            job["argv"][job["argv"].index(name)] = timed["path"]
        report["level"] = 6
        with self.assertRaisesRegex(ValueError, "encoder mismatch"):
            replay(report)
        timed["encoder_argv"] = [report["programs"]["gzip"]["argv"][0], "-n", "-6", "-c", "--",
                                 report["input"]["path"]]
        with self.assertRaisesRegex(ValueError, "member count"):
            replay(report)
        timed["members"] = 1
        replay(report)
        report["level"] = 9
        with self.assertRaisesRegex(ValueError, "encoder mismatch"):
            replay(report)

    def test_member_count_includes_empty_members_across_reads(self):
        data = b"first" + b"second"
        encoded = b"".join(gzip.compress(part, mtime=0) for part in (b"first", b"", b"second"))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "archive"
            path.write_bytes(encoded)
            digest = hashlib.sha256(data).hexdigest()
            for size in (1, len(gzip.compress(b"first", mtime=0)), len(encoded)):
                with self.subTest(size=size), patch("apps.gzip.measurements.CHUNK", size):
                    self.assertEqual(run.verify(path, digest, len(data), concatenated=True),
                                     (hashlib.sha256(encoded).hexdigest(), 3))
            with self.assertRaisesRegex(RuntimeError, "trailing gzip"):
                run.verify(path, digest, len(data))

    def test_quiet_marker_before_publication_retains_artifacts_without_a_report(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scratch = root / "samples"
            scratch.mkdir()
            pause, report = root / "hold", root / "report.json"
            args = ["run.py", "--qq-bin", sys.executable, "--json", str(report), "--pause-file", str(pause)]

            def build(qq, binary, child_env):
                binary.write_bytes(b"test executable")
                return dict(compiler_sha256=run.digest(qq), receipt=dict(artifact_sha256=run.digest(binary)))

            def sample(*args, pause_file, **kwargs):
                self.assertEqual(pause_file, pause)
                pause.touch()
                return {}

            with (patch.object(sys, "argv", args), patch.object(run.tempfile, "mkdtemp", return_value=str(scratch)),
                  patch.object(run.shutil, "which", return_value=sys.executable),
                  patch.object(run, "probe_gzip", return_value="gzip 1.13"),
                  patch.object(run, "build_qq", side_effect=build),
                  patch.object(run, "make_corpus", side_effect=lambda path, *args: path.write_bytes(b"input")),
                  patch.object(run, "capture_runtime", return_value={}),
                  patch.object(run, "compare", side_effect=sample), patch.object(run, "summary_rows") as summary_rows,
                  redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors):
                self.assertEqual(run.main(), 75)
            summary_rows.assert_not_called()
            self.assertFalse(report.exists())
            self.assertEqual((scratch / "mixed.bin").read_bytes(), b"input")
            self.assertIn(f"artifacts={scratch}", errors.getvalue())

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("gzip"), "requires Linux and GNU gzip")
    def test_comparison_checks_inputs_before_printing_with_or_without_a_report(self):
        fixture = recorded(operation="compress", schema=2)
        samples = {key: fixture[key] for key in ("warmup", "rounds")}
        for row in samples["rounds"]:
            for sample in row:
                sample["ru_inblock"] = 0
        existing = b"previous report"

        def build(qq, binary, child_env):
            binary.write_bytes(b"test executable")
            return dict(compiler_sha256=run.digest(qq), receipt=dict(artifact_sha256=run.digest(binary)))

        cases = (
            ("reads", "input blocks"),
            ("probe", "zlib-ng-native executable changed during preparation"),
            ("duplicate", "flate2-rust-backend and zlib-ng-native use the same executable"),
            ("mount", "benchmark mounts changed"),
            ("runtime", "benchmark library dependencies changed"),
            ("path", "report.json"),
            (None, ""),
        )
        for save, (failure, expected_error) in product((True, False), cases):
            if failure == "path" and not save:
                continue
            with self.subTest(failure=failure, save=save), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                scratch, report = root / "samples", root / "report.json"
                scratch.mkdir()
                native = root / "adapter"
                executable = sys.executable
                if failure == "probe":
                    native.write_bytes(b"original")
                    native.chmod(0o700)
                    executable = str(native)
                args = ["run.py", "--qq-bin", sys.executable, "--zlib-ng-native-bin", executable]
                if save:
                    args.extend(["--json", str(report), "--comparison"])

                if failure == "duplicate":
                    args.extend(["--flate2-rust-bin", sys.executable])

                check_output = subprocess.check_output

                def version(command, **kwargs):
                    if command == [native, "--version"]:
                        native.write_bytes(b"replacement")
                        return "2.3.3"
                    return check_output(command, **kwargs)

                def compare(*args, **kwargs):
                    if failure == "path":
                        report.write_bytes(existing)
                    samples["rounds"][-1][-1]["ru_inblock"] = 8 if failure == "reads" else 0
                    return samples

                class Output(StringIO):
                    def write(output, value):
                        if save and failure is None and value.startswith("median "):
                            self.assertTrue(report.is_file())
                        return super().write(value)

                output, errors = Output(), StringIO()
                changed = {"changed": True}
                with (patch.object(sys, "argv", args),
                      patch.object(run.tempfile, "mkdtemp", return_value=str(scratch)),
                      patch.object(run, "build_qq", side_effect=build),
                      patch.object(run, "make_corpus", side_effect=lambda path, *_: path.write_bytes(b"input")),
                      patch.object(run, "measurement_storage",
                                   side_effect=[{}, changed if failure == "mount" else {}]),
                      patch.object(run, "capture_runtime", side_effect=[{}, changed if failure == "runtime" else {}]),
                      patch.object(subprocess, "check_output", side_effect=version),
                      patch.object(run, "compare", side_effect=compare) as measured,
                      redirect_stdout(output), redirect_stderr(errors)):
                    status = run.main()
                medians = [line for line in output.getvalue().splitlines() if line.startswith("median ")]
                if not save:
                    self.assertFalse(report.exists())
                if failure is None:
                    self.assertEqual(status, 0, errors.getvalue())
                    self.assertEqual(len(medians), 3)
                    if save:
                        saved = json.loads(report.read_bytes())
                        self.assertEqual(saved["schema"], 4)
                        self.assertEqual(saved["rounds"], samples["rounds"])
                else:
                    self.assertEqual(status, 1)
                    self.assertIn(expected_error, errors.getvalue())
                    self.assertFalse(medians)
                    if failure in ("duplicate", "probe"):
                        measured.assert_not_called()
                    self.assertEqual((scratch / "mixed.bin").read_bytes(), b"input")
                    if failure == "path":
                        self.assertEqual(report.read_bytes(), existing)
                    elif save and failure == "reads":
                        saved = json.loads(report.read_bytes())
                        self.assertEqual(saved["rounds"], samples["rounds"])
                        self.assertIsNone(saved["summary"])
                    else:
                        self.assertFalse(report.exists())

    def test_dispatch_checks_balance_and_linux_affinity_before_preparation(self):
        def dispatch(argv, *, env):
            with patch.object(sys, "argv", argv[2:]):
                return run.main()

        safety = dict(root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, reachable_trust_count=0)
        args = ["flagship.py", "--qq", sys.executable, "gzip", "--compare"]
        with (patch.object(sys, "platform", "linux"), patch.object(run.isolation, "affinity", return_value=[1, 2]),
              patch.object(flagship, "check_qq", return_value=safety),
              patch.object(flagship.subprocess, "call", side_effect=dispatch),
              patch.object(run.tempfile, "mkdtemp", side_effect=AssertionError("unexpected preparation")) as prepare,
              redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors):
            with patch.object(sys, "argv", [*args, "--runs=9"]), self.assertRaises(SystemExit) as rejected:
                flagship.main()
            self.assertEqual(rejected.exception.code, 2)
            self.assertIn("complete blocks of 6 for 3 programs", errors.getvalue())
            with patch.object(sys, "argv", [*args, "--runs=12"]):
                self.assertEqual(flagship.main(), 1)
            self.assertIn("affinity to one CPU", errors.getvalue())
        prepare.assert_not_called()

    def test_comparison_uses_the_selected_programs_to_pick_a_block_size(self):
        cases = (
            ([], 6, 3, 6, 12),
            (["--zlib-ng"], 10, 4, 12, 12),
            (["--zlib-ng", "--cramjam"], 12, 5, 10, 10),
            (["--zlib-ng", "--cramjam", "--zig-bin", sys.executable], 10, 6, 6, 12),
            (["--zlib-ng-native-bin", sys.executable, "--decode", "--flate2-rust-bin", sys.executable],
             9, 4, 12, 12),
            (["--zlib-ng-cli", __file__, "--klauspost-bin", sys.executable], 9, 4, 12, 12),
        )
        for options, rounds, programs, block, suggested in cases:
            with self.subTest(options=options, rounds=rounds):
                args = ["run.py", "--comparison", "--runs", str(rounds), *options]
                with (patch.object(sys, "argv", args), redirect_stderr(StringIO()) as errors,
                      patch.object(run.tempfile, "mkdtemp", side_effect=AssertionError("unexpected preparation"))):
                    with self.assertRaises(SystemExit) as rejected:
                        run.main()
                self.assertEqual(rejected.exception.code, 2)
                self.assertIn(f"complete blocks of {block} for {programs} programs", errors.getvalue())
                self.assertIn(f"Use --runs {suggested} or omit --runs.", errors.getvalue())

    @unittest.skipUnless(shutil.which("gzip"), "requires GNU gzip")
    def test_balanced_defaults_and_direct_smoke_reach_the_selected_jobs(self):
        inline = ("qq", "gzip", "python-zlib")
        native = ("qq", "gzip", "zlib-ng-native", "flate2-rust-backend")
        cases = (
            (["--comparison"], 12, inline, True),
            (["--comparison", "--runs", "24", "--zlib-ng-native-bin", sys.executable,
              "--flate2-rust-bin", __file__], 24, native, True),
            (["--runs", "3"], 3, inline, False),
            (["--runs", "9", "--zlib-ng-native-bin", sys.executable,
              "--flate2-rust-bin", __file__], 9, native, False),
        )

        def build(qq, binary, child_env):
            self.assertEqual(binary.parent, scratch)
            self.assertEqual(child_env["TMPDIR"], str(scratch))
            binary.write_bytes(b"test executable")
            return dict(compiler_sha256=run.digest(qq), receipt={"artifact_sha256": run.digest(binary)})

        def make_corpus(path, *args):
            path.write_bytes(b"test input")

        for options, rounds, programs, comparison in cases:
            with self.subTest(options=options), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                scratch = root / "physical" / "run"
                scratch.mkdir(parents=True)
                linked = root / "linked workspace"
                linked.symlink_to(scratch.parent, target_is_directory=True)
                args = ["run.py", "--qq-bin", sys.executable, *options]
                with (patch.object(run.tempfile, "mkdtemp", return_value=str(linked / scratch.name)),
                      patch.object(sys, "argv", args), patch.object(run, "build_qq", side_effect=build),
                      patch.object(run, "make_corpus", side_effect=make_corpus),
                      patch.object(run, "capture_runtime", return_value={}) as runtime,
                      patch.object(run, "measurement_storage", return_value={}) as storage,
                      patch.object(run, "compare", return_value=dict(warmup=[], rounds=[])) as compare,
                      patch.object(run, "summary_rows", return_value={}) as summary_rows,
                      patch.object(run, "print_summary") as display, redirect_stdout(StringIO())):
                    self.assertEqual(run.main(), 0)
                self.assertFalse(scratch.exists())
                compare.assert_called_once()
                self.assertEqual(tuple(compare.call_args.args[0]), programs)
                self.assertEqual(compare.call_args.args[1], rounds)
                self.assertEqual(summary_rows.call_count, int(comparison))
                self.assertEqual(display.call_count, int(comparison))
                expected = 2 if comparison and sys.platform == "linux" else 0
                self.assertEqual(runtime.call_count, expected)
                self.assertEqual(storage.call_count, expected)


class BuildReceipt(unittest.TestCase):
    def test_runner_path_survives_replay(self):
        runner = Path(run.__file__).resolve()
        with TemporaryDirectory() as directory:
            link = Path(directory) / "compress.py"
            link.symlink_to(runner)
            for path in (runner.parent / "../gzip/run.py", link):
                with self.subTest(path=path), patch.object(sys, "path", sys.path.copy()):
                    report = recorded(schema=2)
                    report["qq"]["argv"][-1] = str(runpy.run_path(str(path))["APP"])
                    replay(report)

    def test_replay_distinguishes_commands_from_published_files(self):
        report = recorded(schema=2)
        argv = report["programs"]["gzip"]["argv"]
        argv[0] = "/opt/tools/../bin/gzip"
        replay(report)
        for name in ("/./qq.out", "//qq.out", "/.//zlib-ng-native", "/dir/.", "/bin/gzip\0"):
            argv[0] = name
            with self.subTest(name=name), self.assertRaises(ValueError):
                replay(report)

    def test_gzip_build_checks_the_full_release_receipt(self):
        with TemporaryDirectory() as directory:
            compiler, program = Path(directory) / "compiler", Path(directory) / "qq-gzip"
            compiler.write_bytes(b"compiler")
            program.write_bytes(b"gzip executable")
            path = program.with_suffix(".json")
            receipt = dict(schema=1, compiler="0.8.21", target="native", release=True, backend_verified=False,
                           artifact_bytes=program.stat().st_size, artifact_sha256=run.digest(program),
                           source_sha256="a" * 64, bounds_proved=1, bounds_retained=2,
                           reachable_trust_count=1, reachable_extern_count=0, verified_functions=0,
                           verified_instructions=0, verified_branches=0, verified_syscalls=0,
                           verified_indirect_calls=0)
            safety = dict.fromkeys(("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors",
                                    "possible_leaks", "disproved", "reachable_extern_count"), 0)
            safety.update(ok=True, extern=0, reachable_trust_count=1)
            with (patch.object(run, "check_qq", return_value=safety),
                  patch.object(run.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
                  redirect_stdout(StringIO())):
                path.write_text(json.dumps(receipt))
                saved = run.build_qq(compiler, program, {})
                self.assertEqual(saved["receipt"], receipt)
                self.assertEqual(saved["safety"], safety)
                for field, value, error in (
                    ("artifact_bytes", float(receipt["artifact_bytes"]), "invalid receipt artifact_bytes"),
                    ("source_sha256", "unknown", "invalid receipt source digest"),
                    ("backend_verified", True, "receipt verification flag"),
                    ("verified_functions", 1, "unverified receipt contains verifier counts"),
                    ("reachable_extern_count", 1, "without reachable externs"),
                    ("reachable_trust_count", 2, "reachable_trust_count"),
                ):
                    with self.subTest(field=field):
                        changed = dict(receipt, **{field: value})
                        path.write_text(json.dumps(changed))
                        with self.assertRaisesRegex(ValueError, error):
                            run.build_qq(compiler, program, {})
                path.write_text('{"schema": 9, ' + json.dumps(receipt)[1:])
                with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
                    run.build_qq(compiler, program, {})


if __name__ == "__main__":
    unittest.main()
