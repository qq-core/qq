# SPDX-License-Identifier: Apache-2.0
"""Exercise the runtime runner with relative files and isolated executions."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import safety_cfg_cutover_runtime as runtime
    from .cases import Case
else:
    import safety_cfg_cutover_runtime as runtime
    from cases import Case


class RuntimeFixtureTests(unittest.TestCase):
    def test_fixture_resolves_a_symlinked_directory(self):
        case = Case("symlink_root", "io", "run", "pass", "main(): _=0\n")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "actual"
            target.mkdir()
            link = root / "linked"
            link.symlink_to(target, target_is_directory=True)
            source = runtime.fixture(case, link / "fixture")
            self.assertEqual(source, target / "fixture" / "symlink_root.qq")
            self.assertEqual(source.read_text(), case.code)

    def test_each_execution_starts_with_the_complete_fixture(self):
        case = Case("reads_input", "io", "run", "pass", "main(): _=0\n", src_rel="main.qq",
                    extra_files=(("input.txt", "same starting data"),),
                    profiles=(("interp", ("-t", "interp")),))
        binaries = {"stage0": Path("qqc"), "selfhost": Path("qq")}
        seen = set()

        def run(_row, label, command, cwd, _env, _timeout):
            self.assertEqual(label, "run")
            self.assertEqual(cwd, cwd.resolve())
            self.assertEqual(command[-1], cwd / "main.qq")
            self.assertEqual((cwd / "main.qq").read_text(), case.code)
            self.assertNotIn(cwd, seen)
            seen.add(cwd)
            data = cwd / "input.txt"
            self.assertEqual(data.read_text(), "same starting data")
            data.write_text("changed by the current execution")
            return {}, subprocess.CompletedProcess(command, 0, b"expected output\n", b"")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            actual = root / "actual"
            actual.mkdir()
            link = root / "linked"
            link.symlink_to(actual, target_is_directory=True)
            with patch.object(runtime, "invoke", side_effect=run), \
                    patch.object(runtime, "codegen_receipt", return_value=(None, b"")):
                result = runtime.run_case(case, tuple(runtime.profiles(case)), binaries=binaries,
                                          sdk=root / "std", directory=link, timeout=1)
        self.assertTrue(result["ok"])
        self.assertEqual(len(seen), 4)

    def test_substitutions_do_not_cover_requested_direct_targets(self):
        flags = ("-t", "aarch64", "--release")
        case = Case("direct", "calls", "run", "pass", "main(): _=0\n", profiles=(("a64-rel", flags),))
        for resolved, expected in (
                (("a64-rel", flags, ()), "exact"),
                (("x64-rel", ("-t", "x86_64-linux", "--release"), ()), "substituted"),
                (None, "unavailable")):
            with self.subTest(expected=expected), patch.object(runtime, "_host_profile", return_value=resolved):
                coverage = runtime.target_coverage([tuple(runtime.profiles(case))])
                self.assertEqual(coverage["stage0"]["delegated"], 1)
                self.assertEqual(coverage["selfhost"][expected], 1)
                self.assertEqual(runtime.requested_targets_covered(coverage), expected == "exact")

    def test_failed_build_keeps_the_checker_receipt(self):
        case = Case("rejects", "calls", "run", "pass", "main(): _=0\n")
        flags = ("-t", "native")
        profile = runtime.Profile("nat-dev", flags, "stage0", flags)
        marker = {"stage": "stage0", "frontend_ok": False}
        stderr = runtime.PREFIX + json.dumps(marker).encode() + b"\ncompiler error\n"
        row = {}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with patch.object(runtime.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], 1, b"", stderr)):
                with self.assertRaisesRegex(runtime.GateError, "build exited 1"):
                    runtime.run_mode(row, profile, Path("qqc"), case, root, root / "std", True, 1)
        self.assertEqual(row["build"]["checker"], marker)
        self.assertIn("compiler error", row["build"]["stderr_tail"])


if __name__ == "__main__":
    unittest.main()
