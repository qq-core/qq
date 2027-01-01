"""Keep saved search rounds bound to their actual runtime libraries."""

from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from isolation import MAX_COUNTER
from run import BLOCK, TIERS, order, read_rounds, report, runtime_identity, validate_sample, write_rows


class RuntimeTest(unittest.TestCase):
    def test_saved_sample_metrics_match_the_launcher_range(self):
        maximum = (1 << 63) - 1
        sample = dict(name="qq", ns=MAX_COUNTER, peak_kib=maximum - 3, involuntary_switches=maximum,
                      input_blocks=maximum, pages=MAX_COUNTER, resident=MAX_COUNTER)
        cache_pages = {"full": MAX_COUNTER, "byte": MAX_COUNTER, "page_size": 4096}
        validate_sample(sample, "byte", "warm", cache_pages)
        for field, value in (("ns", MAX_COUNTER + 1), ("peak_kib", False), ("input_blocks", None),
                             ("peak_kib", maximum), ("peak_kib", maximum + 1),
                             ("involuntary_switches", maximum + 1), ("input_blocks", maximum + 1)):
            with self.subTest(field=field, value=value):
                with self.assertRaisesRegex(ValueError, "Invalid timing, memory or page counts"):
                    validate_sample(dict(sample, **{field: value}), "byte", "warm", cache_pages)

    def test_resume_rejects_changed_library_and_runtime_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp).resolve()
            directory = work / "linux"
            directory.mkdir()
            library = directory / "relative library.so"
            library.write_bytes(b"original")
            loader = work / "loader.so"
            loader.write_bytes(b"loader")
            programs = ("qq", "rg")
            info = dict(vs_rg=True, programs=dict.fromkeys(programs, {}))

            def resolve(argv, **options):
                self.assertEqual(options["cwd"], directory)
                if argv[1].name != "qq":
                    return subprocess.CompletedProcess(argv, 1, "", "not a dynamic executable\n")
                return subprocess.CompletedProcess(argv, 0,
                    f"linux-vdso.so.1 (0x1)\nlibexample.so => ./{library.name} (0x2)\n{loader} (0x3)\n", "")

            settings = dict(LD_BIND_NOW="", RUST_MIN_STACK="2097152")
            with (patch("apps.flagship.subprocess.run", side_effect=resolve),
                  patch.dict(os.environ, settings, clear=True)):
                runtime = runtime_identity(work, info)
                libs = runtime["libraries"]
                self.assertEqual([lib["path"] for lib in libs["qq"]], [str(library), str(loader)])
                self.assertEqual(libs["rg"], [])
                self.assertEqual(libs["sample"], [])
                case = work / "byte-literal-warm.jsonl"
                pages = {"full": 100, "byte": 100, "page_size": 4096}
                samples = [dict(name=name, ns=1, peak_kib=None, involuntary_switches=0,
                                input_blocks=0, pages=100, resident=100) for name in programs]
                cohort = {"runtime": runtime, "rounds": {"byte": BLOCK}, "host": {"cpus": [12, 13], "pagesize": 4096}}
                row = dict(cohort=cohort, index=0, mode="byte", query="literal", cache="warm",
                           samples=samples, vmhwm_kib=dict.fromkeys(programs))
                case.write_text(json.dumps(row) + "\n")
                self.assertEqual(read_rounds(case, row["cohort"], programs, pages), [row])
                old = dict(runtime, settings_sha256="98c8aec014622d1e315261e90a419719b63ddf393fc1deb0ed38244b996a65d9")
                with self.assertRaisesRegex(ValueError, "Inconsistent measurement"):
                    read_rounds(case, dict(cohort, runtime=old), programs, pages)
                for key, value in (("LD_BIND_NOW", "1"), ("RUST_MIN_STACK", "33554432"),
                                   ("MALLOC_MMAP_THRESHOLD_", "4096"), ("MALLOC_ARENA_MAX", "1")):
                    with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                        tuned = runtime_identity(work, info)
                        self.assertEqual(tuned["libraries"], libs)
                        with self.assertRaisesRegex(ValueError, "Inconsistent measurement"):
                            read_rounds(case, dict(cohort, runtime=tuned), programs, pages)
                for api, value in (("sched_getscheduler", os.sched_getscheduler(0) ^ 1),
                                   ("sched_getparam", os.sched_param(os.sched_getparam(0).sched_priority ^ 1)),
                                   ("getpriority", os.getpriority(os.PRIO_PROCESS, 0) ^ 1)):
                    with self.subTest(api=api), patch.object(os, api, return_value=value):
                        changed = runtime_identity(work, info)
                        with self.assertRaisesRegex(ValueError, "Inconsistent measurement"):
                            read_rounds(case, dict(cohort, runtime=changed), programs, pages)
                library.write_bytes(b"replaced")
                changed = runtime_identity(work, info)
                self.assertEqual(changed["settings_sha256"], runtime["settings_sha256"])
                with self.assertRaisesRegex(ValueError, "Inconsistent measurement"):
                    read_rounds(case, dict(cohort, runtime=changed), programs, pages)

    def test_report_reads_saved_runtime_without_querying_live_libraries(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp).resolve()
            (work / "runs").mkdir()
            programs = ("qq", "rg")
            pages = {"full": 100, "byte": 100, "repo": 100, "page_size": 4096}
            info = dict(vs_rg=True, programs=dict.fromkeys(programs), corpus={"cache_pages": pages})
            prepared = json.dumps(info).encode()
            (work / "prepared.json").write_bytes(prepared)
            library = dict(name="libexample.so", path="/original-host/libexample.so", sha256="a" * 64, bytes=80)
            runtime = dict(settings_sha256="b" * 64, libraries={"qq": [library], "rg": [], "sample": []})
            cohort = dict(runtime=runtime, prepared_sha256=sha256(prepared).hexdigest(),
                          host=dict(pagesize=4096, cpus=[12, 13], siblings=["12,28", "13,29"], clock_ticks=100),
                          rounds=dict.fromkeys(TIERS, BLOCK))
            rows = []
            blocks = {("qq", 0): 16, ("qq", 1): 544}
            for index in range(BLOCK):
                samples = [dict(name=name, ns=1000000, peak_kib=800, involuntary_switches=0,
                                input_blocks=blocks.get((name, index), 0), pages=100, resident=100)
                           for name in order(programs, index)]
                row = dict(cohort=cohort, index=index, mode="byte", query="literal", cache="warm", samples=samples)
                if index == 0:
                    row["vmhwm_kib"] = dict.fromkeys(programs, 900)
                rows.append(json.dumps(row))
            (work / "runs/byte-literal-warm.jsonl").write_text("\n".join(rows) + "\n")
            coverage = {"byte": dict(programs=list(programs), workers=2)}
            write_rows(work / "runs/coverage.json", [dict(cohort=cohort, tiers=coverage)])
            args = SimpleNamespace(work=work, tier="byte", query="literal", cache="warm")
            with patch("run.verify") as verify, patch("run.runtime_identity", side_effect=AssertionError(
                    "offline report queried the live loader")), redirect_stdout(io.StringIO()) as stdout:
                report(args)
            self.assertIn("Diagnostic timing. Sibling counters are unavailable", stdout.getvalue())
            verify.assert_called_once_with(work, info, check_link_inputs=False)
            summary_path = work / "summary-byte-literal-warm.json"
            summary = json.loads(summary_path.read_bytes())
            self.assertEqual(summary["cohort"]["runtime"], runtime)
            self.assertEqual({r["name"]: (r["input_blocks_total"], r["samples_with_input_blocks"])
                              for r in summary["results"]}, {"qq": (560, 2), "rg": (0, 0)})
            self.assertIn(f"560 input blocks in 2/{BLOCK} runs", stdout.getvalue())
            self.assertEqual({row["name"]: row["median_ms"] for row in summary["results"]},
                             dict.fromkeys(programs, 1.0))
            self.assertEqual(summary["cpu_isolation"]["byte-literal-warm"]["status"], "diagnostic")
            self.assertEqual(stdout.getvalue().count("  diagnostic\n"), len(programs))
            self.assertEqual([row["diagnostic"] for row in summary["results"]], [True] * len(programs))
            summary_path.unlink()
            for prior in (None, b'{"previous": "report"}\n'):
                with self.subTest(has_prior_summary=prior is not None):
                    if prior is not None:
                        summary_path.write_bytes(prior)
                    with patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                        with self.assertRaisesRegex(ValueError, "checks failed for byte-literal-warm") as failure:
                            report(args, require_isolation=True)
                    self.assertIn("input blocks for byte-literal-warm", str(failure.exception))
                    self.assertEqual(summary_path.read_bytes() if summary_path.exists() else None, prior)
                    self.assertEqual(stdout.getvalue(), "")

            observed = [json.loads(row) for row in rows]
            for row in observed:
                for i, entry in enumerate(row["samples"]):
                    offset = (row["index"] * len(programs) + i) * 2_000_000
                    points = [offset + t for t in (0, 1, 2, 1_000_002, 1_000_003, 1_000_004)]
                    entry["sibling_counters"] = dict(window_ns=points,
                                                     counters=dict.fromkeys(("28", "29"), [100, 200, 100, 200]))
            samples = work / "runs/byte-literal-warm.jsonl"
            write_rows(samples, observed)
            saved_summary = summary_path.read_bytes()
            with patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                with self.assertRaisesRegex(ValueError, "input blocks for byte-literal-warm"):
                    report(args, require_isolation=True)
                self.assertEqual(summary_path.read_bytes(), saved_summary)
                self.assertEqual(stdout.getvalue(), "")
                report(args)
            summary = json.loads(summary_path.read_bytes())
            self.assertEqual(summary["cpu_isolation"]["byte-literal-warm"]["status"], "qualified")
            self.assertTrue(all(row["diagnostic"] for row in summary["results"]))
            self.assertIn("Warm searches recorded input blocks", stdout.getvalue())

            cold = [dict(row, cache="cold", samples=[dict(s, resident=0) for s in row["samples"]]) for row in observed]
            write_rows(samples.with_name("byte-literal-cold.jsonl"), cold)
            with patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                report(SimpleNamespace(work=work, tier="byte", query="literal", cache="cold"), require_isolation=True)
            self.assertIn("560 input blocks", stdout.getvalue())
            self.assertNotIn("diagnostic", stdout.getvalue())

            for row in observed:
                for entry in row["samples"]:
                    entry["input_blocks"] = 0
            write_rows(samples, observed)
            with patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                report(args, require_isolation=True)
            self.assertIn("Passed the sibling CPU counter checks", stdout.getvalue())
            summary = json.loads(summary_path.read_bytes())
            self.assertEqual(summary["cpu_isolation"]["byte-literal-warm"]["status"], "qualified")
            self.assertEqual(stdout.getvalue().count("  diagnostic\n"), 0)
            self.assertEqual([row["diagnostic"] for row in summary["results"]], [False] * len(programs))

            end_of_first = observed[0]["samples"][-1]["sibling_counters"]
            start_of_second = observed[1]["samples"][0]["sibling_counters"]
            first_points = start_of_second["window_ns"]
            start_of_second["window_ns"] = end_of_first["window_ns"]
            write_rows(samples, observed)
            saved_summary = summary_path.read_bytes()
            with self.assertRaisesRegex(ValueError, "overlap between samples"):
                read_rounds(samples, cohort, programs, pages)
            with patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                with self.assertRaisesRegex(ValueError, "overlap between samples"):
                    report(args, require_isolation=True)
            self.assertEqual(summary_path.read_bytes(), saved_summary)
            self.assertEqual(stdout.getvalue(), "")
            start_of_second["window_ns"] = first_points

            extra_round_memory = dict(observed[1], vmhwm_kib=observed[0]["vmhwm_kib"])
            sample = dict(observed[1]["samples"][0], vmhwm_kib=None)
            extra_sample_memory = dict(observed[1], samples=[sample, *observed[1]["samples"][1:]])
            malformed = (
                (extra_round_memory, r"Unexpected isolated VmHWM readings.*round 1"),
                (extra_sample_memory, r"Timed samples cannot contain isolated VmHWM readings"),
            )
            for invalid, reason in malformed:
                with self.subTest(reason=reason), patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                    write_rows(samples, [observed[0], invalid, *observed[2:]])
                    with self.assertRaisesRegex(ValueError, reason):
                        report(args, require_isolation=True)
                    self.assertEqual(summary_path.read_bytes(), saved_summary)
                    self.assertEqual(stdout.getvalue(), "")

            first = observed[0]
            for reading in (1, 899, 901):
                bad = dict(first, vmhwm_kib=dict(first["vmhwm_kib"], qq=reading))
                write_rows(samples, [bad, *observed[1:]])
                with self.subTest(kib=reading), self.assertRaisesRegex(ValueError, "Invalid isolated VmHWM"):
                    read_rounds(samples, cohort, programs, pages)
            for name in programs:
                missing = dict(first, vmhwm_kib=dict(first["vmhwm_kib"], **{name: None}))
                write_rows(samples, [missing, *observed[1:]])
                previous = summary_path.read_bytes()
                with patch("run.verify"), redirect_stdout(io.StringIO()) as stdout:
                    with self.assertRaisesRegex(ValueError, f"Missing isolated VmHWM for byte-literal-warm/{name}"):
                        report(args, require_isolation=True)
                    self.assertEqual(summary_path.read_bytes(), previous)
                    self.assertEqual(stdout.getvalue(), "")
                    report(args)
                self.assertIn("separate VmHWM unavailable", stdout.getvalue())
                rows = json.loads(summary_path.read_bytes())["results"]
                self.assertTrue(all(row["diagnostic"] for row in rows))
                self.assertEqual([row["name"] for row in rows if row["vmhwm_kib"] is None], [name])
            with patch("run.verify"):
                for invalid in ([], dict(first, cohort=[]), dict(first, cohort=dict(cohort, host=[cohort["host"]]))):
                    write_rows(work / "runs/byte-literal-warm.jsonl", [invalid, *observed[1:]])
                    with self.assertRaisesRegex(ValueError, "Incompatible measurements"):
                        report(args)
                write_rows(work / "runs/byte-literal-warm.jsonl", [dict(first, samples=[None]), *observed[1:]])
                with self.assertRaisesRegex(ValueError, "Inconsistent measurement"):
                    report(args)


if __name__ == "__main__":
    unittest.main()
