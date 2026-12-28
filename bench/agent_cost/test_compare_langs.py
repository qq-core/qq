"""Offline comparison and renderer checks. Run with python3 bench/agent_cost/test_compare_langs.py."""
import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

if __package__:
    from . import compare_langs as compare
else:
    import compare_langs as compare

check_qq_task = compare.check_qq_task
render_markdown = compare.render_markdown
timed_run = compare.timed_run


def report(tokens=True, tools=()):
    meta = dict(platform="Linux aarch64", qq="qq 1.2", qq_build="qq build --release", qq_source_revision="" + "a" * 40, qq_sha256="abc123", clang=None, rustc=None, go=None, python3=None,
                tokenizer="js-tiktoken" if tokens else "unavailable", compile_runs=1, exec_runs=1, warmup=0)
    source = dict(chars=45, loc=3, o200k=13 if tokens else None, cl100k=14 if tokens else None)
    build = dict(source, compile_ms=9, run_ms=2, bin_bytes=256)
    langs = dict(qq=build)
    for key, tool in tools:
        meta[tool] = tool
        langs[key] = dict(build, compile_ms=3, run_ms=1, bin_bytes=128)
    safety = dict(ok=True, root_unsafe_blocks=0, root_uses_mem=0, unsafe_blocks=0, uses_mem=0,
                  ownership_errors=0, possible_leaks=0, proved=1)
    task = dict(task="fixture", stdout="ok", qq_safety=safety, langs=langs,
                qq_code=dict(source, o200k=8 if tokens else None))
    return dict(meta=meta, tasks=[task], tot_calibration=[])


class ReportTests(unittest.TestCase):
    def test_inconsistent_output(self):
        for outputs, warmup in (((b"1", b"2"), 0), ((b"42\n", b" 42\t"), 0), ((b"42\n", b"42\r\n"), 1)):
            runs = [subprocess.CompletedProcess([], 0, out) for out in outputs]
            with self.subTest(outputs=outputs, warmup=warmup), patch("subprocess.run", side_effect=runs), \
                    self.assertRaisesRegex(ValueError, "stdout changed across runs"):
                timed_run(["fixture"], runs=2 - warmup, warmup=warmup)

    def test_cross_language_stdout_before_display(self):
        def invoke(cmd, **kwargs):
            if cmd[0] == "qq":
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"executable")
                return subprocess.CompletedProcess(cmd, 0, b"")
            if cmd[0] == "python3":
                return subprocess.CompletedProcess(cmd, 0, b"42\r\n")
            return subprocess.CompletedProcess(cmd, 0, b"42\n")

        safety = report()["tasks"][0]["qq_safety"]
        with patch.object(compare, "check_qq_task", return_value=safety), \
                patch.object(compare, "tokenize_batch", return_value=None), \
                patch.object(compare, "qq_build_receipt", return_value={}), \
                patch.object(compare, "file_sha256", return_value="fixture"), \
                patch("shutil.which", side_effect=lambda name: name if name == "python3" else None), \
                patch("subprocess.run", side_effect=invoke), \
                self.assertRaisesRegex(ValueError, r"01_tot python printed .* expected"):
            compare.run_suite("qq", compile_runs=1, exec_runs=1, warmup=0)

    def test_required_counts(self):
        for diff, error in (('{"total":0,"passed":0,"failed":0}', "qq d"),
                            ('{"total":1,"passed":1,"failed":0}', "safety")):
            runs = [subprocess.CompletedProcess([], 0, out) for out in (diff, '{"ok":true}')]
            with patch("subprocess.run", side_effect=runs), self.assertRaisesRegex(ValueError, error):
                check_qq_task("qq", "fixture.qq", {})
        runs = [subprocess.CompletedProcess([], 0, '{"total":1,"passed":1,"failed":0}'),
                subprocess.CompletedProcess([], 0, '{"ok":true,"root_unsafe_blocks":false,"root_uses_mem":0,"ownership_errors":0,"possible_leaks":0}')]
        with patch("subprocess.run", side_effect=runs), self.assertRaisesRegex(ValueError, "safety"):
            check_qq_task("qq", "fixture.qq", {})

    def test_default_release_build(self):
        builds = []
        file_sha256 = compare.file_sha256

        def invoke(cmd, **kwargs):
            if cmd[0] == "git":
                return subprocess.CompletedProcess(cmd, 0, "a" * 40)
            if cmd[0] == "qq":
                self.assertEqual(cmd[:3], ["qq", "build", "--release"])
                path = Path(cmd[cmd.index("-o") + 1])
                self.assertFalse(path.exists())
                path.write_bytes(b"executable")
                builds.append(cmd)
                if len(cmd) == 8:
                    receipt = dict(release=True, target="x86_64-linux", artifact_sha256=file_sha256(path))
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(receipt))
                self.assertEqual(len(cmd), 6)
            return subprocess.CompletedProcess(cmd, 0, b"ok\n")

        safety = report()["tasks"][0]["qq_safety"]
        with patch.object(compare, "check_qq_task", return_value=safety), \
                patch.object(compare, "file_sha256", side_effect=lambda p: "abc123" if p == "qq" else file_sha256(p)), \
                patch("shutil.which", return_value=None), patch("subprocess.run", side_effect=invoke) as runner:
            data = compare.run_suite("qq", compile_runs=1, exec_runs=1, warmup=0)
        self.assertTrue(data["tasks"])
        self.assertEqual(data["meta"]["qq_source_revision"], "a" * 40)
        count = len(data["tasks"])
        self.assertEqual(runner.call_count, 3 * count + 1)
        self.assertEqual(builds[count:], [cmd + ["--receipt", "-"] for cmd in builds[:count]])
        last_builds = runner.call_args_list[-count-1:-1]
        self.assertTrue(all(call.args[0][-2:] == ["--receipt", "-"] for call in last_builds))
        for task in data["tasks"]:
            self.assertEqual(list(task["langs"]), ["qq"])
            self.assertEqual(task["qq_build_receipt"]["target"], "x86_64-linux")
            self.assertEqual(task["stdout"], "ok")

    def test_build_receipt_must_match_the_timed_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app"
            path.write_bytes(b"timed")
            measured = compare.file_sha256(path)
            for rebuilt, target, digest in ((b"different", "native", measured),
                                             (b"timed", "native", "other"),
                                             (b"timed", "", measured)):
                def invoke(cmd, **kwargs):
                    path.write_bytes(rebuilt)
                    receipt = dict(release=True, target=target, artifact_sha256=digest)
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(receipt))

                path.write_bytes(b"timed")
                with self.subTest(rebuilt=rebuilt, target=target, digest=digest), \
                        patch("subprocess.run", side_effect=invoke), self.assertRaisesRegex(ValueError, "timed executable"):
                    compare.qq_build_receipt(["qq", "build", "--release"], path, {})

    def test_partial_tools(self):
        data = report(tools=[("c", "clang")])
        data["tasks"].append(dict(data["tasks"][0], task="second"))
        text = render_markdown(data)
        self.assertIn("| `C` | 26 | 28 |", text)
        self.assertIn("`16` `o200k_base` tokens for code alone and `26` including tests", text)
        self.assertNotIn("None", text)

    def test_no_tokenizer_or_optional_tools(self):
        text = render_markdown(report(tokens=False))
        self.assertIn("| `qq` (incl. `test`) | — | — | 45 | 3 | — |", text)
        self.assertIn("unavailable", text)
        self.assertIn("Matched stdout", text)
        self.assertIn("must match byte for byte across runs and languages", text)
        self.assertNotIn("source totaled", text)
        self.assertNotIn("None", text)

    def test_one_qq_build_configuration(self):
        text = render_markdown(report())
        self.assertEqual(text.count("`qq build --release`"), 5)
        self.assertIn("The qq source revision is `" + "a" * 40 + "` and binary SHA-256 is `abc123`", text)
        self.assertNotIn("qq aarch64", text)
        self.assertNotIn("qq native -O3", text)
        rows = text.splitlines()
        for index, row in enumerate(rows[:-1]):
            if row.startswith("|") and rows[index + 1].startswith("| ---"):
                self.assertEqual(row.count("|"), rows[index + 1].count("|"), row)

    def test_task_scope_caveats(self):
        data = report()
        data["meta"]["platform"] = "Linux x86_64"
        text = render_markdown(data)
        self.assertIn("`04_kv_json` task uses `std/json`", text)
        self.assertIn("task-specific scanners in Rust and C", text)
        self.assertIn("`05_crc32` task uses bundled `std/bytes.crc32`", text)
        self.assertIn("Build receipts are missing", text)
        self.assertNotIn("Clang `-O3`", text)
        self.assertNotIn("PCLMULQDQ", text)
        self.assertIn("Rust and C update a 256-entry table one byte at a time", text)
        self.assertIn("Go and Python use their standard-library CRC-32 helpers", text)

    def test_render_reports_recorded_routes(self):
        data = report()
        data["tasks"][0]["qq_build_receipt"] = {"target": "x86_64-linux"}
        text = render_markdown(data)
        self.assertIn("All qq executables used `x86_64-linux`", text)
        data["tasks"].append(dict(data["tasks"][0], task="linked", qq_build_receipt={"target": "native"}))
        text = render_markdown(data)
        self.assertIn("`fixture` used `x86_64-linux`, `linked` used `native`", text)
        self.assertEqual(text.count("`qq build --release`"), 5)

    def test_slower_qq(self):
        text = render_markdown(report(tools=[("c", "clang"), ("go", "go"), ("rust", "rustc"), ("python", "python3")]))
        self.assertIn("| **Median** | **9.0** | **3.0** | **3.0**", text)
        self.assertIn("median binary size was `256 B`", text)
        self.assertIn("Across 1 Task", text)
        for claim in ("Mach-O", "faster", "beating", "byte-identical", "Cold Compile"):
            self.assertNotIn(claim, text)


if __name__ == "__main__":
    unittest.main()
