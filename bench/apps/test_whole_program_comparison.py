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


class ProgramTest(unittest.TestCase):
    cases = {
        "reports": (b"/\xff\t503\t3\t20\r\n/\xff\t200\t9\t5", b"/\xff\t2\t1\t12\t5\t20\t20\n"),
        # Fold duplicate samples into a prefix with its own count. Frame names are byte strings.
        "stacks": (
            b"run;open file;\xff 2\r\nrun 3\nrun;open file 5\nrun;open file;z 1\nrun;open file;\xff 7",
            b"run\t18\t3\nrun;open file\t15\t5\nrun;open file;z\t1\t1\nrun;open file;\xff\t9\t9\n",
        ),
        # The cheaper route goes around the 9. A blocked border prevents row ends from connecting.
        "terrain": (
            struct.pack("<II12B", 4, 3, 1, 9, 1, 1, 1, 1, 1, 0, 0, 0, 0, 1),
            struct.pack("<12I", 0, 9, 4, 5, 1, 2, 3, *([0xffffffff] * 5)),
        ),
        "links": (b'<input name=q>', b'{"links":[],"fields":[{"tag":"input","attrs":{"name":"q"},"text":""}]}\n'),
    }

    def check_program(self, name, lang, build=None, env=None):
        source = runner.source_paths([name])[name][lang]
        data, expected = self.cases[name]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "input"
            if build:
                binary = Path(directory) / "program"
                subprocess.run([*build, "-o", binary, source], cwd=ROOT, env=env, check=True, timeout=60)
                cmd = [binary, path]
            else:
                cmd = [sys.executable, *runner.PYTHON_FLAGS, source, path]
            path.write_bytes(data)
            self.assertEqual(subprocess.check_output(cmd, timeout=5), expected)
            if sys.platform == "linux" and Path("/dev/full").exists():
                with open("/dev/full", "wb") as full:
                    result = subprocess.run(cmd, stdout=full, stderr=subprocess.PIPE, timeout=5)
                self.assertGreater(result.returncode, 0, result.stderr)
                if lang == "qq":
                    self.assertEqual(result.returncode, 1, result.stderr)
                    if name != "terrain":  # Returns a status directly.
                        self.assertIn(b"write", result.stderr)
            if name == "reports":
                # An oversized route goes between two buffered rows, including the final flush.
                routes = (b"/a", b"/b" + b"\xff" * 16384, b"/c")
                path.write_bytes(b"".join(key + b"\t500\t2\t3\n" for key in reversed(routes)))
                expected = b"".join(key + b"\t1\t1\t2\t3\t3\t3\n" for key in routes)
                self.assertEqual(subprocess.check_output(cmd, timeout=5), expected)
                largest = b"18446744073709551615"
                path.write_bytes(b"/max\t500\t000" + largest + b"\t9\n")
                self.assertEqual(subprocess.check_output(cmd, timeout=5), b"/max\t1\t1\t" + largest + b"\t9\t9\t9\n")
                # A missing field must not consume the following row. The latency ends at the line boundary.
                invalid = [
                    b"/broken\n/ok\t200\t1\t2\n", b"/extra\t200\t1\t2\t3\n", b"/extra\t200\t1\t2\t",
                    b"/empty\t200\t\t2\n", b"/digit\t200\t1\t:\n",
                ]
                if lang != "Python":  # Python integers have no 64-bit limit.
                    invalid += [b"/large\t200\t18446744073709551616\t9\n", b"/large\t200\t18446744073709551620\t9\n"]
                for row in invalid:
                    with self.subTest(row=row):
                        path.write_bytes(row)
                        result = subprocess.run(cmd, capture_output=True, timeout=5)
                        self.assertGreater(result.returncode, 0, result.stdout)

    @unittest.skipUnless(QQ, "needs qq")
    def test_qq_programs(self):
        env = dict(os.environ, QQ_STD=str(ROOT / "std"))
        for name in self.cases:
            with self.subTest(name=name):
                self.check_program(name, "qq", [QQ, "build", "--release"], env)

    @unittest.skipUnless(shutil.which("rustc"), "needs rustc")
    def test_rust_programs(self):
        for name in ("reports", "stacks", "terrain"):
            with self.subTest(name=name):
                self.check_program(name, "Rust", ["rustc", "--edition=2024", "-C", "opt-level=3"])

    @unittest.skipUnless(shutil.which("go"), "needs Go")
    def test_go_programs(self):
        env = runner.go_build_env()
        version = subprocess.check_output(["go", "version"], text=True, env=env, timeout=10)
        release = re.search(r"\bgo(\d+)\.(\d+)", version)
        # maps.Keys, strings.Lines and range over an integer arrived in different releases.
        for name, minor in (("reports", 23), ("stacks", 24), ("terrain", 22)):
            with self.subTest(name=name):
                if release and tuple(map(int, release.groups())) < (1, minor):
                    self.skipTest(f"{name} needs Go 1.{minor}")
                self.check_program(name, "Go", ["go", "build", "-trimpath"], env)

    def test_python_programs(self):
        for name in ("reports", "stacks", "terrain"):
            with self.subTest(name=name):
                self.check_program(name, "Python")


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


class SourceCostTest(unittest.TestCase):
    def test_partial_formatter_output_never_reaches_token_counts(self):
        code = "answer() uint: 42\n"
        first = 'test "first":\n assert(answer()==42)\n'
        second = 'test "second":\n assert(answer()>0)\n'
        with TemporaryDirectory() as directory:
            path = Path(directory) / "example.qq"
            path.write_text(code + first + second, encoding="utf-8")
            for pretty in ("", first + second, code, code + first, code + second + second):
                result = subprocess.CompletedProcess([], 0, pretty)
                with self.subTest(pretty=pretty), patch.object(subprocess, "run", return_value=result), \
                        patch.object(runner, "tokenize_batch") as tokenize:
                    with self.assertRaisesRegex(ValueError, "fmt"):
                        runner.source_metrics({"example": {"qq": path}}, "qq", {})
                    tokenize.assert_not_called()


class ComparisonScheduleTest(unittest.TestCase):
    def run_cli(self, *args):
        def verified(names, rounds, rss):
            self.assertEqual(names, ["reports"])
            self.assertFalse(rss)
            programs = {lang: dict(ns=[2_000_000] * rounds, lines=10, o200k=20, prod_o200k=20)
                        for lang in runner.LANGS}
            programs["qq"].update(prod_o200k=12, test_o200k=8, qq_pretty_prod_o200k=15)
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
                rows = [line.split() for line in output.splitlines() if line.startswith("qq ")]
                self.assertEqual(rows, [["qq", "2.00", "10", "20", "15"]])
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
