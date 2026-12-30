#!/usr/bin/env python3
"""Check output verification in mixed standard library runs."""

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import torture_stdlib as runner


class Verification(unittest.TestCase):
    def invoke(self, backends, *options):
        commands = []

        def capture(cmd, timeout, cwd):
            commands.append(cmd)
            if len(cmd) > 1 and cmd[1] == "build":
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"program")
            return 0, "OK\n", "", False

        argv = ["torture_stdlib", "--qq", sys.executable, "--selfhost", sys.executable,
                "--group", "fixture", "--backends", backends, *options]
        case = runner.TortureCase("fixture", "probe", 'main() uses io: puts("OK")')
        with (patch.object(sys, "argv", argv), patch.dict(runner.ALL_GROUPS, fixture=lambda: [case]),
              patch.object(runner, "direct_runner", return_value=()),
              patch.object(runner, "run_cmd", capture), redirect_stdout(io.StringIO())):
            self.assertEqual(runner.main(), 0)
        return commands

    def test_mixed_backends(self):
        names = "c11,x86_64-linux,interp,c11-sh,riscv64-linux,interp-sh"
        for options in ([], ["--verify-output"]):
            calls = self.invoke(names, *options)
            self.assertEqual(len(calls), 10)
            verified = [cmd[cmd.index("-t") + 1] for cmd in calls if "--verify-output" in cmd]
            self.assertEqual(verified, ["x86_64-linux", "riscv64-linux"] if options else [])

    def test_interpreters_only(self):
        calls = self.invoke("interp,interp-sh", "--verify-output")
        self.assertEqual([cmd[1] for cmd in calls], ["run", "run"])
        self.assertFalse(any("--verify-output" in cmd for cmd in calls))

    def test_no_direct_target(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stop:
            self.invoke("c11,interp-sh", "--verify-output")
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("--verify-output requires a direct target", err.getvalue())


if __name__ == "__main__":
    unittest.main()
