"""Check Go and Python reference settings without building tools or taking timings."""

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


class ReferenceEnvironmentTest(unittest.TestCase):
    def test_build_and_version_share_reported_overrides(self):
        profiles = (("x86_64", "native", None), ("x86_64", "x86_64-linux", 62), ("aarch64", "aarch64-linux", 183))
        for machine, target, elf_machine in profiles:
            with self.subTest(target=target):
                self._check_build_report(machine, target, elf_machine)

    def _check_build_report(self, machine, target, elf_machine):
        pins = {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off", "GOOS": "", "GOARCH": "",
                "GOAMD64": "", "GOARM64": "", "GOEXPERIMENT": ""}
        go_calls, build_calls, measured = {}, {}, {}

        def tool(cmd, **kwargs):
            name, action = cmd[:2]
            if name == "go":
                go_calls[action] = kwargs.get("env")
            if name == "go" and action == "version":
                stdout = "go version go1.27.5 linux/amd64\n"
            elif name == qq and action == "--version":
                stdout = "qq 0.test\n"
            elif name == "clang" and action == "--version":
                self.assertEqual(target, "native")
                stdout = "clang version test\n"
            elif name == "rustc" and action == "-V":
                stdout = "rustc test (fake build)\n"
            elif action == "fmt":
                stdout = Path(cmd[-1]).read_text(encoding="utf-8")
            elif action == "build" or name == "rustc":
                build_calls[os.fspath(name)] = list(map(os.fspath, cmd))
                artifact = cmd[cmd.index("-o") + 1]
                artifact.write_bytes(b"program")
                if name == qq:
                    if elf_machine is not None:
                        header = b"\x7fELF\x02\x01\x01" + bytes(11) + elf_machine.to_bytes(2, "little")
                        artifact.write_bytes(header.ljust(64, b"\0"))
                    binary = runner.digest(artifact)
                    receipt = dict(schema=1, compiler="0.test", target=target, release=True,
                                   source_sha256="0" * 64, artifact_sha256=binary["exe_sha256"],
                                   artifact_bytes=binary["exe_bytes"], backend_verified=False,
                                   bounds_proved=0, bounds_retained=0, reachable_trust_count=0,
                                   reachable_extern_count=0, **dict.fromkeys(COUNTERS, 0))
                    cmd[cmd.index("--receipt") + 1].write_text(json.dumps(receipt), encoding="utf-8")
                stdout = ""
            else:
                self.fail(f"Unexpected command {cmd}")
            return SimpleNamespace(stdout=stdout, returncode=0)

        def fixture(path):
            path.write_bytes(b"fixture")
            return b"reference"

        def samples(commands, path, expected, orders):
            measured.update(commands)
            return dict.fromkeys(commands, [1]), dict.fromkeys(commands, expected)

        with tempfile.TemporaryDirectory() as temp:
            qq = Path(temp) / "qq"
            qq.write_bytes(b"compiler")
            qq.chmod(0o755)
            original = {"QQ_BIN": str(qq), "GOENV": "local-config", "GOFLAGS": "-gcflags=all=-N",
                        "GOWORK": "local-workspace", "GOTOOLCHAIN": "go1.27.5", "GOCACHE": "local-cache",
                        "GOARCH": "386", "GOAMD64": "v3", "GOARM64": "v9.0", "GOEXPERIMENT": "none"}
            parent = original.copy()
            output = io.StringIO()
            with patch.object(os, "environ", parent), patch.object(sys, "argv", ["run.py", "--json", "--runs", "1"]), \
                    patch.object(runner, "RUN_A64", False), patch.object(runner, "require_tools"), \
                    patch("platform.system", return_value="Linux"), \
                    patch("platform.machine", return_value=machine), \
                    patch("platform.processor", return_value=machine), \
                    patch.object(runner, "TASKS", {"reports": fixture}), \
                    patch.object(runner.subprocess, "run", tool), \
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
        self.assertEqual(report["target"], target)
        self.assertIs(report["backend_verified"], False)
        self.assertEqual("Clang" in report["versions"], target == "native")
        self.assertEqual(report.get("go_environment"), pins)
        self.assertEqual(report.get("go_runtime_unset"), ["GODEBUG", "GOGC", "GOMAXPROCS", "GOMEMLIMIT"])
        self.assertEqual(report.get("python_flags"), ["-I"])
        script = runner.source_paths(["reports"])["reports"]["Python"]
        self.assertEqual(measured["Python"], [sys.executable, *report["python_flags"], script])
        commands = report["build_argv"]["reports"]
        self.assertEqual(commands, {lang: build_calls[tool] for lang, tool in
                                    (("qq", str(qq)), ("Rust", "rustc"), ("Go", "go"))})
        self.assertEqual(commands["qq"][1:4], ["build", "--release", "--receipt"])
        self.assertEqual(commands["qq"][-2], "-o")
        self.assertEqual(len(commands["qq"]), 8)
        rust = commands["Rust"]
        self.assertEqual(rust[1:5], ["--edition=2024", "-C", "opt-level=3", f"--remap-path-prefix={runner.ROOT}=."])
        self.assertEqual(rust[5:7], [str(runner.source_paths(["reports"])["reports"]["Rust"]), "-o"])
        self.assertEqual(len(rust), 8)

    def test_runtime_defaults_cover_warmup_samples_and_peak_memory(self):
        original = dict(PATH="tools", GODEBUG="inittrace=1", GOGC="25", GOMAXPROCS="8", GOMEMLIMIT="32MiB")
        parent = original.copy()
        launches = []

        def run(command, **kwargs):
            launches.append(kwargs.get("env"))
            if command[0] == "time":
                command[2].write_text("2048\n")
            return SimpleNamespace(stdout=b"result", returncode=0)

        with tempfile.TemporaryDirectory() as tmp, patch.object(os, "environ", parent), \
                patch.object(runner, "timed_run", lambda *a, **kw: (run(*a, **kw), 1)), \
                patch.object(runner.subprocess, "run", run):
            path = Path(tmp) / "stacks"
            commands = {"qq": ["qq"], "Go": ["go"]}
            runner.measure(commands, path, b"result", [["qq", "Go"], ["Go", "qq"]])
            for cmd in commands.values():
                runner.peak_kib(cmd, path, b"result")
        self.assertEqual(launches, [{"PATH": "tools"}] * 6)
        self.assertEqual(parent, original)

    def test_direct_build_keeps_the_collector_call_and_pins_go_overrides(self):
        src = runner.source_paths(["reports"])["reports"]
        ambient = {"GOENV": "user", "GOFLAGS": "-gcflags=all=-N", "GOWORK": "work", "GOTOOLCHAIN": "local"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            physical = root / "real" / "output"
            physical.mkdir(parents=True)
            link = root / "link"
            link.symlink_to(physical.parent, target_is_directory=True)
            with patch.object(os, "environ", ambient), patch.object(runner, "run") as tool:
                commands = runner.build(src, link / "output", "qq", None)
        self.assertEqual(commands, {"qq": [physical / "qq"], "Rust": [physical / "rust"], "Go": [physical / "go"],
                                    "Python": [sys.executable, "-I", src["Python"]]})
        qq = tool.call_args_list[0].args[0]
        self.assertEqual(qq[qq.index("--receipt") + 1], physical / "qq.json")
        self.assertEqual(tool.call_args.args[0], ["go", "build", "-trimpath", "-o", physical / "go", src["Go"]])
        self.assertEqual(tool.call_args.kwargs["env"], {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off",
                                                       "GOOS": "", "GOARCH": "", "GOAMD64": "", "GOARM64": "",
                                                       "GOEXPERIMENT": "", "GOTOOLCHAIN": "local"})


if __name__ == "__main__":
    unittest.main()
