"""Exercise gzip comparison admission before building or timing any program."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps import flagship
from apps.gzip import run


class Comparison(unittest.TestCase):
    def test_dispatch_rejects_a_partial_block_before_building(self):
        def dispatch(argv, *, env):
            with patch.object(sys, "argv", argv[2:]):
                return run.main()

        safety = dict(root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, reachable_trust_count=0)
        args = ["flagship.py", "--qq", sys.executable, "gzip", "--compare", "--runs=9"]
        with (TemporaryDirectory() as directory, patch.object(run.tempfile, "mkdtemp", return_value=directory),
              patch.object(sys, "argv", args), patch.object(flagship, "check_qq", return_value=safety),
              patch.object(flagship.subprocess, "call", side_effect=dispatch),
              patch.object(run, "build_qq", side_effect=RuntimeError("unexpected build")) as build,
              redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors):
            with self.assertRaises(SystemExit) as rejected:
                flagship.main()
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("complete blocks of 6 for 3 programs", errors.getvalue())
        build.assert_not_called()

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
              "--flate2-rust-bin", sys.executable], 24, native, True),
            (["--runs", "3"], 3, inline, False),
            (["--runs", "9", "--zlib-ng-native-bin", sys.executable,
              "--flate2-rust-bin", sys.executable], 9, native, False),
        )

        def build(qq, binary, child_env):
            binary.write_bytes(b"test executable")
            return dict(compiler_sha256=run.digest(qq), receipt={"artifact_sha256": run.digest(binary)})

        def make_corpus(path, *args):
            path.write_bytes(b"test input")

        for options, rounds, programs, comparison in cases:
            with self.subTest(options=options), TemporaryDirectory() as directory:
                scratch = Path(directory) / "run"
                scratch.mkdir()
                args = ["run.py", "--qq-bin", sys.executable, *options]
                with (patch.object(run.tempfile, "mkdtemp", return_value=str(scratch)),
                      patch.object(sys, "argv", args), patch.object(run, "build_qq", side_effect=build),
                      patch.object(run, "make_corpus", side_effect=make_corpus),
                      patch.object(run, "compare", return_value={}) as compare,
                      patch.object(run, "summarize", return_value={}) as summarize, redirect_stdout(StringIO())):
                    self.assertEqual(run.main(), 0)
                compare.assert_called_once()
                self.assertEqual(tuple(compare.call_args.args[0]), programs)
                self.assertEqual(compare.call_args.args[1], rounds)
                self.assertEqual(summarize.call_count, int(comparison))


if __name__ == "__main__":
    unittest.main()
