"""Offline comparison and renderer checks. Run with python3 bench/agent_cost/test_compare_langs.py."""
import json
import os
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


def report(tokens=True, tools=()):
    meta = dict(
        platform="Linux aarch64", qq="qq 1.2", qq_build="qq build --release", suite_source_revision="a" * 40,
        qq_sha256="abc123", clang=None, rustc=None, go=None, python3=None,
        tokenizer="js-tiktoken" if tokens else "unavailable", compile_runs=1, exec_runs=1, warmup=0,
    )
    source = dict(chars=45, loc=3, o200k=13 if tokens else None, cl100k=14 if tokens else None)
    build = dict(source, compile_ms=9, run_ms=2, bin_bytes=256)
    langs = dict(qq=build)
    for key, tool in tools:
        meta[tool] = tool
        langs[key] = dict(build, compile_ms=3, run_ms=1, bin_bytes=128)
    safety = dict(ok=True, root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, unsafe_blocks=0, uses_mem=0,
                  ownership_errors=0, possible_leaks=0, proved=1)
    task = dict(task="fixture", stdout="ok", qq_safety=safety, langs=langs,
                qq_code=dict(source, o200k=8 if tokens else None))
    return dict(meta=meta, tasks=[task], tot_calibration=[])


class ReportTests(unittest.TestCase):
    def test_calibration_uses_checked_in_functions(self):
        for suffix, marker in (("qq", "tot("), ("py", "def tot("), ("rs", "fn tot("),
                               ("go", "func tot("), ("c", "static double tot(")):
            with self.subTest(suffix=suffix):
                path = compare.TASKS_DIR / "01_tot" / f"prog.{suffix}"
                source = path.read_text(encoding="utf-8")
                expected = marker + source.split(marker, 1)[1].split("\n\n", 1)[0]
                self.assertEqual(compare.tot_source(source), expected)
        for source in ("def total():\n    return 1", "def tot():\ndef run():\n    return 1",
                       "fn tot() {\n    1\nfn run() {\n    2\n}"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "complete top-level tot"):
                compare.tot_source(source)

    def test_source_counts_preserve_raw_and_separate_tests(self):
        original = 'start():\n x=1\n\ntest "first":\n assert(true)\n\nend(): 2\n'
        pretty = 'start():\n    x = 1\n\ntest "first":\n    assert(true)\n\nend(): 2\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prog.qq"
            path.write_text(original, encoding="utf-8")
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, pretty)) as fmt:
                parts = compare.qq_sources("measured-qq", path, original, {})
            self.assertEqual(fmt.call_args.args[0], ["measured-qq", "fmt", "--pretty", str(path)])
            self.assertTrue(fmt.call_args.kwargs["check"])
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(parts["qq_code"], "start():\n x=1\n\nend(): 2\n")
            self.assertEqual(parts["qq_tests"], 'test "first":\n assert(true)\n\n')
            self.assertEqual(parts["qq_pretty"], "start():\n    x = 1\n\nend(): 2\n")
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "")), \
                    self.assertRaisesRegex(ValueError, "fmt"):
                compare.qq_sources("measured-qq", path, original, {})

    def test_format_counts_keep_independent_totals(self):
        data = report()
        first = data["tasks"][0]
        first.update(qq_tests=dict(o200k=6, cl100k=7), qq_pretty=dict(o200k=9, cl100k=11))
        data["tasks"].append(dict(first, task="second", qq_tests=dict(o200k=1, cl100k=2)))
        text = render_markdown(data)
        self.assertIn("| `fixture` | 8 / 14 | 9 / 11 | 6 / 7 |", text)
        self.assertIn("| **Total** | 16 / 28 | 18 / 22 | 7 / 9 |", text)
        self.assertIn("qq fmt --pretty", text)
        data["tasks"][1]["qq_pretty"] = dict(o200k=None, cl100k=11)
        self.assertIn("| **Total** | 16 / 28 | — / 22 | 7 / 9 |", render_markdown(data))

    def test_inconsistent_output(self):
        for outputs, warmup in (((b"1", b"2"), 0), ((b"42\n", b" 42\t"), 0), ((b"42\n", b"42\r\n"), 1)):
            runs = [(subprocess.CompletedProcess([], 0, out), 1) for out in outputs]
            with self.subTest(outputs=outputs, warmup=warmup), patch.object(compare, "timed_run", side_effect=runs), \
                    self.assertRaisesRegex(ValueError, "stdout changed across runs"):
                compare.timed_runs({"qq": ["fixture"]}, [("qq",), ("qq",)], warmup)

    def run_with_tools(self, tools, *, runs=1, warmup=0, compile_runs=1, events=None,
                       wrong=(), bad_first=None, launches=None):
        builds = {}

        def invoke(cmd, **kwargs):
            if launches is not None:
                launches.append((cmd, kwargs))
            if cmd[:3] == ["qq", "fmt", "--pretty"]:
                return subprocess.CompletedProcess(cmd, 0, Path(cmd[3]).read_text(encoding="utf-8"))
            if "-o" in cmd:
                dest = Path(cmd[cmd.index("-o") + 1])
                self.assertFalse(dest.exists())
                if events is not None:
                    events.append(("build", dest.name))
                bad = dest.name == bad_first and dest.name not in builds
                dest.write_bytes(b"wrong" if bad else b"executable")
                builds[dest.name] = cmd
                return subprocess.CompletedProcess(cmd, 0, b"")
            if kwargs.get("text"):
                return subprocess.CompletedProcess(cmd, 0, "fixture")
            path = Path(cmd[0])
            if cmd[0] == "python3":
                self.assertEqual(cmd[1], "-I")
                name = Path(cmd[2]).parent.name + "_py"
            else:
                name = path.stem
            if events is not None:
                events.append(("verify" if path.suffix else "run", name))
            task, ext = name.rsplit("_", 1)
            args, stdout = compare.CASES[task]
            self.assertEqual(cmd[3 if ext == "py" else 1:], args)
            if ext in wrong or (ext != "py" and path.read_bytes() == b"wrong"):
                stdout = stdout.replace(b"\n", b"\r\n")
            return subprocess.CompletedProcess(cmd, 0, stdout)

        safety = report()["tasks"][0]["qq_safety"]
        with patch.object(compare, "check_qq_task", return_value=safety), \
                patch.object(compare, "tokenize_batch", return_value=None), \
                patch.object(compare, "qq_build_receipt", return_value={}), \
                patch.object(compare, "file_sha256", return_value="fixture"), \
                patch("shutil.which", side_effect=lambda name: name if name in tools else None), \
                patch.object(compare, "timed_run", lambda *a, **kw: (invoke(*a, **kw), 1)), \
                patch("subprocess.run", side_effect=invoke):
            return compare.run_suite("qq", compile_runs=compile_runs, exec_runs=runs, warmup=warmup), builds

    def test_clang_flags_on_direct_and_indirect_builds(self):
        launches = []
        with patch.dict(os.environ, CCC_OVERRIDE_OPTIONS="O0", clear=True):
            _, builds = self.run_with_tools(["clang", "rustc", "go"], compile_runs=2, launches=launches)
            self.assertEqual({cmd[0] for cmd in builds.values()}, {"qq", "clang", "rustc", "go"})
            for cmd, options in launches:
                if "-o" in cmd:
                    child = options.get("env")
                    self.assertNotIn("CCC_OVERRIDE_OPTIONS", os.environ if child is None else child, cmd)
            self.assertEqual(os.environ["CCC_OVERRIDE_OPTIONS"], "O0")

    def test_go_build_and_runtime_defaults(self):
        parent = dict(GOTOOLCHAIN="local", GOCACHE="cache", GOFLAGS="-ldflags=-s", GOWORK="work",
                      GOARCH="386", GODEBUG="inittrace=1", GOGC="off", GOMAXPROCS="1", GOMEMLIMIT="32MiB")
        root = Path.cwd().anchor
        caller = os.path.join(root, "caller")
        parent["PATH"] = os.pathsep.join(["tools", root, ""])
        launches = []
        with patch.dict(os.environ, parent, clear=True), patch("os.getcwd", return_value=caller):
            result, _ = self.run_with_tools(["go"], compile_runs=2, warmup=1, launches=launches)
            self.assertEqual(dict(os.environ), parent)
        unset = ("GODEBUG", "GOGC", "GOMAXPROCS", "GOMEMLIMIT")
        pins = dict(GOFLAGS="", GOENV="off", GOWORK="off", GOOS="", GOARCH="",
                    GOAMD64="", GOARM64="", GOEXPERIMENT="")
        runtime = {k: v for k, v in parent.items() if k not in unset}
        search = os.pathsep.join([os.path.join(caller, "tools"), root, caller + os.sep])
        for cmd, kwargs in launches:
            if cmd[0] == "go":
                self.assertEqual(kwargs.get("env"), dict(runtime, PATH=search, **pins))
                self.assertEqual(kwargs.get("cwd"), compare.ROOT)
            elif cmd[0] == "qq":
                self.assertEqual(kwargs["env"]["PATH"], search)
            elif not kwargs.get("text") and "-o" not in cmd:
                self.assertEqual(kwargs.get("env"), runtime)
        self.assertEqual(result["meta"]["go_runtime_unset"], unset)
        self.assertEqual(result["meta"]["go_environment"], pins)

    def test_rounds_match_process_order_after_all_builds(self):
        exts = {"qq": "qq", "c": "c", "rust": "rs", "go": "go", "python": "py"}
        tools = ["clang", "rustc", "go", "python3"]
        for count in (2, 3, 4, 5):
            events = []
            data, _ = self.run_with_tools(tools[:count - 1], compile_runs=None, runs=None, warmup=2, events=events)
            expected = []
            for row in data["tasks"]:
                task = row["task"]
                self.assertEqual(len(row["langs"]), count)
                for phase, label, skip in (("compile", "build", 0), ("run", "run", 2)):
                    keys = [k for k in row["langs"] if phase == "run" or k != "python"]
                    order = row[f"{phase}_order"]
                    runs = data["meta"]["compile_runs" if phase == "compile" else "exec_runs"]
                    self.assertGreaterEqual(runs, 9)
                    self.assertEqual(len(order), runs + skip)
                    for group in order:
                        self.assertCountEqual(group, keys)
                        expected.extend((label, f"{task}_{exts[k]}") for k in group)
                    for column in zip(*order[skip:]):
                        self.assertCountEqual(column, keys * (runs // len(keys)))
                    for k in keys:
                        self.assertEqual(len(row["langs"][k][f"{phase}_ns"]), runs)
                for group in row["compile_order"][:-1]:
                    expected.extend(("verify", f"{task}_{exts[k]}") for k in group)
            self.assertEqual(events, expected)
            rendered = render_markdown(data)
            self.assertIn("once per round", rendered)
            self.assertEqual(data["meta"].get("python_flags"), ("-I",) if count == 5 else None)
            self.assertEqual("`python3 -I`" in rendered, count == 5)

    def test_earlier_build_must_give_the_exact_answer(self):
        for key, ext in (("qq", "qq"), ("c", "c"), ("rust", "rs"), ("go", "go")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"06_cli_filter {key} build 1 printed"):
                self.run_with_tools(["clang", "rustc", "go"], compile_runs=3, bad_first=f"06_cli_filter_{ext}")

    def test_exact_answer_even_when_all_outputs_agree(self):
        for tools, wrong, first in (([], ["qq"], "qq"), (["python3"], ["py"], "python"),
                                    (["clang", "python3"], ["qq", "c", "py"], "qq")):
            with self.subTest(tools=tools), self.assertRaisesRegex(ValueError, f"01_tot {first} printed .* expected"):
                self.run_with_tools(tools, wrong=wrong)

    def test_reference_commands_match_recorded_flags(self):
        data, builds = self.run_with_tools(["clang", "rustc", "go"])
        recorded = data["meta"]["reference_builds"]
        self.assertEqual(recorded, {"c": ["clang", "-O3"], "rust": ["rustc", "-C", "opt-level=3"],
                                    "go": ["go", "build"]})
        self.assertIn("05_crc32", [row["task"] for row in data["tasks"]])
        for row in data["tasks"]:
            task = row["task"]
            flags = ["-lz"] if task == "05_crc32" else []
            for key, ext in (("c", "c"), ("rust", "rs")):
                source = compare.TASKS_DIR / task / f"prog.{ext}"
                cmd = builds[f"{task}_{ext}"]
                self.assertEqual(cmd[:-2], [*recorded[key], str(source), *flags])
                self.assertEqual(row["langs"][key].get("link_flags", []), flags)
            self.assertEqual(builds[f"{task}_go"][:2], recorded["go"])
            self.assertNotIn("-lz", builds[f"{task}_qq"])

        # Saved reports must keep their own settings across changes to the runner.
        for level in (3, 2):
            recorded["rust"] = ["rustc", "-C", f"opt-level={level}"]
            self.assertEqual(render_markdown(data).count(f"`rustc -C opt-level={level}`"), 3)
        del data["meta"]["reference_builds"]
        self.assertEqual(render_markdown(data).count("`rustc -O`"), 3)

    def test_required_counts(self):
        passed = '{"total":1,"passed":1,"failed":0}'
        safe = dict(report()["tasks"][0]["qq_safety"], unsafe_blocks=3, uses_mem=2)

        def check(diff=passed, safety=None):
            raw = json.dumps(safe) if safety is None else safety
            runs = [subprocess.CompletedProcess([], 0, out) for out in (diff, raw)]
            with patch("subprocess.run", side_effect=runs):
                return check_qq_task("qq", "fixture.qq", {})

        self.assertEqual(check(), safe)
        for diff in ('{"total":0,"passed":0,"failed":0}', '{"skipped":false,' + passed[1:],
                     '{"failed":1,' + passed[1:]):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                check(diff)
        for changes in (dict(root_extern=1), dict(root_unsafe_blocks=False), dict(ownership_errors=1),
                        dict(possible_leaks=1), dict(unsafe_blocks=-1), dict(proved=True)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "safety"):
                check(safety=json.dumps(dict(safe, **changes)))
        for raw in ('{"ok":true}', '{"root_extern":1,' + json.dumps(safe)[1:]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                check(safety=raw)

    def test_relative_path_cannot_add_search_directories(self):
        with patch("os.getcwd", return_value="caller" + os.pathsep + "extra"):
            with self.assertRaisesRegex(ValueError, "relative PATH"):
                compare.root_env({"PATH": "tools"})

    def test_tool_version_ignores_local_files_outside_path(self):
        cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PATH="bin"):
            try:
                os.chdir(tmp)
                Path("bin").mkdir()
                Path("rustc").touch()
                self.assertIsNone(compare.tool_version(["rustc", "--version"]))
            finally:
                os.chdir(cwd)

    def test_default_release_build(self):
        builds = []
        events = []
        file_sha256 = compare.file_sha256

        def invoke(cmd, **kwargs):
            if cmd[0] == "git":
                return subprocess.CompletedProcess(cmd, 0, "a" * 40)
            if cmd[:3] == ["qq", "fmt", "--pretty"]:
                return subprocess.CompletedProcess(cmd, 0, Path(cmd[3]).read_text(encoding="utf-8"))
            if cmd[0] == "qq":
                self.assertEqual(cmd[:3], ["qq", "build", "--release"])
                path = Path(cmd[cmd.index("-o") + 1])
                self.assertFalse(path.exists())
                path.write_bytes(b"executable")
                builds.append(cmd)
                if len(cmd) == 8:
                    events.append("receipt")
                    receipt = dict(release=True, target="x86_64-linux", artifact_sha256=file_sha256(path))
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(receipt))
                self.assertEqual(len(cmd), 6)
                events.append("build")
                return subprocess.CompletedProcess(cmd, 0, b"")
            events.append("run")
            task = Path(cmd[0]).name.removesuffix("_qq")
            return subprocess.CompletedProcess(cmd, 0, compare.CASES[task][1])

        def strip(tool, path, args, stdout):
            self.assertEqual(tool, "llvm-strip")
            self.assertEqual(path.read_bytes(), b"executable")
            self.assertEqual((args, stdout), compare.CASES[path.name.removesuffix("_qq")])
            events.append("strip")
            return 3

        safety = report()["tasks"][0]["qq_safety"]
        for tool in (None, "llvm-strip"):
            builds.clear()
            events.clear()
            with self.subTest(tool=tool), patch.object(compare, "check_qq_task", return_value=safety), \
                    patch.object(
                        compare, "file_sha256", side_effect=lambda p: "abc123" if p == "qq" else file_sha256(p)
                    ), \
                    patch.object(compare, "timed_run", lambda *a, **kw: (invoke(*a, **kw), 1)), \
                    patch.object(compare, "stripped_size", side_effect=strip), \
                    patch("shutil.which", return_value=None), patch("subprocess.run", side_effect=invoke) as runner:
                data = compare.run_suite("qq", compile_runs=1, exec_runs=1, warmup=0, strip_tool=tool)
                self.assertTrue(data["tasks"])
                self.assertEqual(data["meta"]["suite_source_revision"], "a" * 40)
                count = len(data["tasks"])
                self.assertEqual(runner.call_count, 2 * count + 1)
                self.assertEqual(builds[count:], [cmd + ["--receipt", "-"] for cmd in builds[:count]])
                expected = ["build", "run"] * count + ["receipt"] * count
                self.assertEqual(events, expected + (["strip"] * count if tool else []))
                self.assertEqual(data["meta"].get("strip_tool"), tool)
                for task in data["tasks"]:
                    self.assertEqual(list(task["langs"]), ["qq"])
                    full = task["langs"]["qq"]
                    for key in ("chars", "loc"):
                        self.assertEqual(full[key], task["qq_code"][key] + task["qq_tests"][key])
                    self.assertEqual(task["qq_pretty"], task["qq_code"])
                    self.assertIsNone(task["qq_tests"]["o200k"])
                    self.assertEqual(task["langs"]["qq"]["bin_bytes"], len(b"executable"))
                    self.assertEqual(task["langs"]["qq"].get("stripped_bin_bytes"), 3 if tool else None)
                    self.assertEqual(task["qq_build_receipt"]["target"], "x86_64-linux")
                    self.assertEqual(task["stdout"] + "\n", compare.CASES[task["task"]][1].decode())

    def test_stripped_copy_keeps_exact_stdout_and_original(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / "app"
            exe.write_bytes(b"original")
            copy = exe.with_name("stripped-app")

            def invoke(cmd, **kwargs):
                self.assertTrue(kwargs["check"])
                if cmd[0] == "llvm-strip":
                    self.assertEqual(cmd[1:], ["--strip-all", "-o", str(copy), str(exe)])
                    self.assertEqual(exe.read_bytes(), b"original")
                    copy.write_bytes(b"copy")
                    return subprocess.CompletedProcess(cmd, 0)
                self.assertEqual(cmd, [str(copy), "WARN", "25000"])
                return subprocess.CompletedProcess(cmd, 0, actual)

            for actual in (b"ok\n", b"ok\r\n"):
                with self.subTest(actual=actual), patch("subprocess.run", side_effect=invoke):
                    if actual == b"ok\n":
                        self.assertEqual(compare.stripped_size("llvm-strip", exe, ["WARN", "25000"], b"ok\n"), 4)
                    else:
                        with self.assertRaisesRegex(ValueError, "changed stdout"):
                            compare.stripped_size("llvm-strip", exe, ["WARN", "25000"], b"ok\n")
                    self.assertEqual(exe.read_bytes(), b"original")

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
                        patch("subprocess.run", side_effect=invoke), \
                        self.assertRaisesRegex(ValueError, "timed executable"):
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
        self.assertNotIn("once per round", text)
        self.assertNotIn("source totaled", text)
        self.assertNotIn("None", text)

    def test_one_qq_build_configuration(self):
        text = render_markdown(report())
        self.assertEqual(text.count("`qq build --release`"), 5)
        self.assertIn("Benchmark checkout HEAD is `" + "a" * 40 + "`. The qq binary SHA-256 is `abc123`", text)
        self.assertNotIn("qq aarch64", text)
        self.assertNotIn("qq native -O3", text)
        rows = text.splitlines()
        for index, row in enumerate(rows[:-1]):
            if row.startswith("|") and rows[index + 1].startswith("| ---"):
                self.assertEqual(row.count("|"), rows[index + 1].count("|"), row)

    def test_task_scope_caveats(self):
        data = report()
        data["meta"]["platform"] = "Linux x86_64"
        data["tasks"][0]["task"] = "05_crc32"
        text = render_markdown(data)
        self.assertIn("`04_kv_json` task uses `std/json`", text)
        self.assertIn("task-specific scanners in Rust and C", text)
        runtime = text.split("## 4. Runtime Latency")[1].split("## 5. Executable")[0]
        self.assertIn("`std/bytes.crc32`", runtime)
        self.assertIn("`@intrinsic(crc32_ieee)`", runtime)
        self.assertIn("didn’t record which path ran", runtime)
        self.assertIn("`06_cli_filter`", text)
        self.assertIn("`memchr` and `memcmp`", text)
        self.assertIn("Build receipts are missing", text)
        self.assertNotIn("Clang `-O3`", text)
        self.assertNotIn("PCLMULQDQ", text)
        self.assertNotIn("system zlib", text)
        self.assertNotIn("crc32.Update", runtime)
        self.assertNotIn("zlib.crc32", runtime)

    def test_crc_links_follow_the_measured_languages(self):
        data = report(tools=[("c", "clang"), ("rust", "rustc")])
        task = data["tasks"][0]
        task["task"] = "05_crc32"
        self.assertNotIn("system zlib", render_markdown(data))
        task["langs"]["rust"]["link_flags"] = ["-lz"]
        self.assertIn("Rust calls system zlib", render_markdown(data))
        task["langs"]["c"]["link_flags"] = ["-lz"]
        self.assertIn("C and Rust call system zlib (`-lz`)", render_markdown(data))
        for lang, tool, helper, absent in [("go", "go", "crc32.Update", "zlib.crc32"),
                                           ("python", "python3", "zlib.crc32", "crc32.Update")]:
            data = report(tools=[(lang, tool)])
            self.assertNotIn("crc32_ieee", render_markdown(data))
            data["tasks"][0]["task"] = "05_crc32"
            text = render_markdown(data)
            self.assertIn(helper, text)
            self.assertNotIn(absent, text)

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
        self.assertIn("median executable size as built was `256 B`", text)
        self.assertIn("Across 1 Task", text)
        for claim in ("Mach-O", "faster", "beating", "byte-identical", "Cold Compile"):
            self.assertNotIn(claim, text)

    def test_size_report_keeps_stripped_and_as_built_separate(self):
        data = report(tools=[("c", "clang")])
        data["meta"]["strip_tool"] = "LLVM version 18"
        langs = data["tasks"][0]["langs"]
        langs["qq"]["stripped_bin_bytes"] = 127
        langs["c"]["stripped_bin_bytes"] = 99
        original, stripped = render_markdown(data).split("### Stripped Copies (Bytes)")
        self.assertIn("| `fixture` | 256 | 128 | — | — |", original)
        self.assertIn("| `fixture` | 127 | 99 | — | — |", stripped)
        self.assertIn("LLVM version 18", stripped)
        self.assertNotIn("Stripped Copies", render_markdown(report()))


if __name__ == "__main__":
    unittest.main()
