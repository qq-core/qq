"""Keep partial whole-program validation runs out of comparison tables."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from apps import run as runner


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
