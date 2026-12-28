"""Check Go reference provenance without building tools or taking timings."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from apps import run as runner
from verify_receipts import COUNTERS


class GoEnvironmentTest(unittest.TestCase):
    def test_build_and_version_share_reported_overrides(self):
        pins = {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off"}
        go_calls = {}

        def tool(cmd, **kwargs):
            name, action = cmd[:2]
            if name == "go":
                go_calls[action] = kwargs.get("env")
            if name == "go" and action == "version":
                stdout = "go version go1.27.5 linux/amd64\n"
            elif action == "--version":
                stdout = "qq 0.test\n" if name == qq else "clang version test\n"
            elif name == "rustc" and action == "-V":
                stdout = "rustc test (fake build)\n"
            elif action == "fmt":
                stdout = cmd[-1].read_text(encoding="utf-8")
            elif action == "build" or name == "rustc":
                artifact = cmd[cmd.index("-o") + 1]
                artifact.write_bytes(b"program")
                if name == qq:
                    binary = runner.digest(artifact)
                    receipt = dict(schema=1, compiler="0.test", target="native", release=True,
                                   source_sha256="0" * 64, artifact_sha256=binary["exe_sha256"],
                                   artifact_bytes=binary["exe_bytes"], backend_verified=False,
                                   bounds_proved=0, bounds_retained=0, reachable_trust_count=0,
                                   reachable_extern_count=0, **dict.fromkeys(COUNTERS, 0))
                    cmd[cmd.index("--receipt") + 1].write_text(json.dumps(receipt), encoding="utf-8")
                stdout = ""
            else:
                self.fail(f"Unexpected command {cmd}")
            return SimpleNamespace(stdout=stdout)

        def fixture(path):
            path.write_bytes(b"fixture")
            return b"reference"

        def samples(commands, path, expected, orders):
            return dict.fromkeys(commands, [1]), dict.fromkeys(commands, expected)

        with tempfile.TemporaryDirectory() as temp:
            qq = Path(temp) / "qq"
            qq.write_bytes(b"compiler")
            qq.chmod(0o755)
            original = {"QQ_BIN": str(qq), "GOENV": "local-config", "GOFLAGS": "-gcflags=all=-N",
                        "GOWORK": "local-workspace", "GOTOOLCHAIN": "go1.27.5", "GOCACHE": "local-cache"}
            parent = original.copy()
            output = io.StringIO()
            with patch.object(os, "environ", parent), patch.object(sys, "argv", ["run.py", "--json", "--runs", "1"]), \
                    patch.object(runner, "RUN_A64", False), patch.object(runner, "require_tools"), \
                    patch.object(runner, "TASKS", {"reports": fixture}), patch.object(runner, "run", tool), \
                    patch.object(runner, "tokenize_batch", return_value=None), \
                    patch.object(runner, "check_app", return_value={}), \
                    patch.object(runner, "measure", samples), redirect_stdout(output):
                runner.main()

        self.assertEqual(list(go_calls), ["version", "build"])
        for action, child in go_calls.items():
            with self.subTest(action=action):
                effective = parent if child is None else child
                self.assertEqual(effective, dict(original, **pins))
                self.assertIsNot(effective, parent)
        self.assertIs(go_calls["version"], go_calls["build"])
        self.assertEqual(parent, original)
        report = json.loads(output.getvalue())
        self.assertEqual(report["runs"], 1)
        self.assertEqual(report["versions"]["Go"], "go1.27.5")
        self.assertEqual(report.get("go_environment"), pins)


if __name__ == "__main__":
    unittest.main()
