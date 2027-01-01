"""Check comparison schedules and the exact bytes accepted for each program."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from apps import run as runner

ROOT = HERE.parents[1]
QQ = shutil.which(os.environ.get("QQ_BIN", str(ROOT / "bin/qq")))


@unittest.skipUnless(sys.platform == "linux" and Path("/dev/full").exists(), "needs /dev/full")
class OutputFailureTest(unittest.TestCase):
    report = b"/a\t200\t1\t8\n", b"/a\t1\t0\t1\t8\t8\t8\n"
    stack = b"run;query 1\n", b"run\t1\t0\nrun;query\t1\t1\n"

    def check_full(self, build, source_file, case, env=None):
        data, expected = case
        with TemporaryDirectory() as directory, open("/dev/full", "wb") as full:
            source = Path(directory) / "input"
            binary = Path(directory) / "program"
            source.write_bytes(data)
            subprocess.run([*build, "-o", binary, source_file], cwd=ROOT, env=env, check=True, timeout=60)
            self.assertEqual(subprocess.check_output([binary, source], timeout=5), expected)
            result = subprocess.run([binary, source], stdout=full, stderr=subprocess.PIPE, timeout=5)
            self.assertGreater(result.returncode, 0, result.stderr)
            return result

    @unittest.skipUnless(QQ, "needs qq")
    def test_qq_checks_stdout_writes(self):
        links = b'<input name=q>', b'{"links":[],"fields":[{"tag":"input","attrs":{"name":"q"},"text":""}]}\n'
        cases = {"reports": self.report, "stacks": self.stack, "links": links}
        for name, paths in runner.source_paths(cases).items():
            with self.subTest(name=name):
                result = self.check_full([QQ, "build", "--release"], paths["qq"], cases[name],
                                         dict(os.environ, QQ_STD=str(ROOT / "std")))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(b"write", result.stderr)

    @unittest.skipUnless(shutil.which("rustc"), "needs rustc")
    def test_rust_terrain_checks_the_final_flush(self):
        # A small binary result without a newline stays in the stdout buffer.
        case = struct.pack("<IIBB", 2, 1, 1, 8), struct.pack("<II", 0, 8)
        self.check_full(["rustc", "--edition=2024", "-C", "opt-level=3"], HERE / "terrain/terrain.rs", case)

    @unittest.skipUnless(shutil.which("go"), "needs Go")
    def test_go_reports_checks_the_write(self):
        env = dict(os.environ, **runner.GO_BUILD_OVERRIDES)
        version = subprocess.check_output(["go", "version"], text=True, env=env, timeout=10)
        release = re.search(r"\bgo(\d+)\.(\d+)", version)
        if release and tuple(map(int, release.groups())) < (1, 23):
            self.skipTest("maps.Keys needs Go 1.23")
        self.check_full(["go", "build", "-trimpath"], HERE / "reports/reports.go", self.report, env)


class LinksOutputTest(unittest.TestCase):
    expected = b'{"links":[{"href":"a&b"}],"fields":[]}'

    def measure(self, *rows):
        results = [subprocess.CompletedProcess([], 0, row, b"") for row in rows]
        with patch.object(runner.subprocess, "run", side_effect=results):
            return runner.measure({"qq": ["qq"]}, Path("links"), self.expected, [["qq"]] * len(rows))

    def test_warmup_refuses_ambiguous_fields_and_other_encodings(self):
        duplicate = br'{"links":[{"href":"wrong","\u0068ref":"a&b"}],"fields":[]}'
        for row in (duplicate, self.expected.decode().encode("utf-16"), self.expected.decode().encode("utf-32")):
            with self.subTest(row=row), self.assertRaisesRegex(RuntimeError, "qq"):
                self.measure(row)

    def test_equivalent_warmup_freezes_the_accepted_bytes(self):
        other = br'{"fields":[],"links":[{"href":"a\u0026b"}]}'
        _, outputs = self.measure(other, other)
        self.assertEqual(outputs["qq"], other)
        with self.assertRaisesRegex(RuntimeError, "run 1"):
            self.measure(other, self.expected)


class ComparisonScheduleTest(unittest.TestCase):
    def run_cli(self, *args):
        def verified(names, rounds, rss):
            self.assertEqual(names, ["reports"])
            self.assertFalse(rss)
            programs = {lang: dict(ns=[2_000_000] * rounds, lines=10, o200k=20) for lang in runner.LANGS}
            task = dict(input_bytes=20, output_bytes=10, programs=programs)
            return dict(platform="test", target="native", versions={}, runs=rounds, tasks={"reports": task})

        output = io.StringIO()
        with patch.object(sys, "argv", ["run.py", "--only", "reports", *args]), redirect_stdout(output), \
                patch.object(runner, "benchmark", side_effect=verified):
            runner.main()
        return output.getvalue()

    def test_partial_runs_keep_raw_json_without_a_comparison_table(self):
        for rounds in (1, 9, 13):
            with self.subTest(rounds=rounds):
                flags = ("--runs", str(rounds))
                output = self.run_cli(*flags)
                unit = "round" if rounds == 1 else "rounds"
                self.assertIn(f"Verified {rounds} {unit} per workload", output)
                self.assertNotIn("Median", output)
                report = json.loads(self.run_cli(*flags, "--json"))
                self.assertEqual(report["comparison_schedule"], dict(complete=False, block_rounds=12))
                for program in report["tasks"]["reports"]["programs"].values():
                    self.assertEqual(len(program["ns"]), rounds)

    def test_complete_blocks_keep_the_default_table_and_record_the_schedule(self):
        for flags, rounds in (((), 12), (("--comparison", "--runs", "24"), 24)):
            with self.subTest(rounds=rounds):
                output = self.run_cli(*flags)
                self.assertIn(f"Median of {rounds} runs", output)
                self.assertEqual(sum(line.startswith("qq ") for line in output.splitlines()), 1)
                report = json.loads(self.run_cli(*flags, "--json"))
                self.assertEqual(report["comparison_schedule"], dict(complete=True, block_rounds=12))

    def test_explicit_comparison_refuses_a_partial_block_before_building(self):
        error = io.StringIO()
        with patch.object(sys, "argv", ["run.py", "--runs", "13", "--comparison"]), redirect_stderr(error), \
                patch.object(runner, "benchmark") as benchmark, self.assertRaises(SystemExit) as stopped:
            runner.main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("requires complete 12-round blocks", error.getvalue())
        benchmark.assert_not_called()


if __name__ == "__main__":
    unittest.main()
