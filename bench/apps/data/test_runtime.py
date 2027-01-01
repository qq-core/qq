"""Bind the data preparation controls and all samples to one runtime."""
from argparse import Namespace
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import pairwise, permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import DEFAULT, patch

import run


class RuntimeTest(unittest.TestCase):
    def check_schedule(self, measured):
        rows = [[s["program"] for s in row] for row in measured["rounds"]]
        warmup = [s["program"] for s in measured["warmup"]]
        self.assertCountEqual(warmup, run.PROGRAMS)
        edges = [(a[-1], b[0]) for a, b in pairwise([warmup, *rows])]
        self.assertEqual(len(set(edges)), run.BLOCK)
        self.assertTrue(all(a != b for a, b in edges))
        for column in zip(*rows, strict=True):
            self.assertCountEqual(column, run.PROGRAMS * 2)
        pairs = Counter(permutations(run.PROGRAMS, 2))
        self.assertEqual(Counter(p for row in rows for p in pairwise(row)), pairs + pairs)

    def test_changed_runtime_cannot_publish_a_measurement(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            prepare = Namespace(directory=work, rows=10, services=2, seed=139, cdeps=None)
            measure = Namespace(directory=work, cpu=12, rounds=run.BLOCK, json=None)
            results = work / "results.json"
            variables = dict(GOMAXPROCS="1", GOGC="100", LOCPATH="/original/locales")
            scheduler = dict(policy=0, priority=0, nice=15)

            def build(work, qq, cdeps):
                (work / "bin").mkdir()
                launcher = work / "sample"
                launcher.write_bytes(b"launcher")
                programs = {}
                for name in run.PROGRAMS:
                    exe = work / "bin" / name
                    exe.write_bytes(name.encode())
                    programs[name] = dict(sha256=run.digest(exe), source=name,
                                          bytes=exe.stat().st_size, compile_ns=1)
                sizes = {name: dict(prod_o200k=1) for name in run.PROGRAMS}
                sizes["qq"]["qq_pretty_prod_o200k"] = 1
                sizes["shared_fixture_o200k"] = 1
                return dict(programs=programs, launcher_sha256=run.digest(launcher),
                            sources=run.snapshot(), sizes=sizes)

            def sample(work, cpu, name, expected, siblings=None):
                # Warmup reads are expected. A CPU without siblings needs no snapshots.
                return dict(program=name, ns=1_000_000, peak_kib=1024, involuntary_switches=0,
                            input_blocks=8 if siblings is None else 0)

            with (patch.multiple(run, build=DEFAULT, check=DEFAULT, verify_prepared_qq=DEFAULT,
                                 host=DEFAULT, sample=DEFAULT, memory_sample=DEFAULT) as stubs,
                  patch("run.os.sched_getaffinity", return_value={12}),
                  patch("apps.runtime.os", SimpleNamespace(environ=variables)),
                  patch("apps.runtime.driver_scheduler", side_effect=scheduler.copy),
                  patch("apps.runtime.linked_libraries", return_value=[]) as libraries,
                  redirect_stdout(StringIO())):
                stubs["build"].side_effect = build
                stubs["check"].return_value = ["fixture"]
                stubs["host"].return_value = {"cpu": measure.cpu, "siblings": "12", "clock_ticks": 100}
                stubs["sample"].side_effect = sample
                stubs["memory_sample"].return_value = 1024
                run.prepare(prepare, Path("qq"))
                scheduler["nice"] = 4

                variables["GOGC"] = "off"
                with self.assertRaisesRegex(ValueError, "Runtime libraries or launch settings changed"):
                    run.measure(measure)
                stubs["sample"].assert_not_called()
                self.assertFalse(results.exists())
                variables["GOGC"] = "100"

                def memory_sample(work, cpu, name, expected):
                    variables["LOCPATH"] = "/different/locales"
                    return 1024

                stubs["memory_sample"].side_effect = memory_sample
                with self.assertRaisesRegex(ValueError, "Runtime libraries or launch settings changed"):
                    run.measure(measure)
                self.assertEqual(stubs["memory_sample"].call_count, len(run.PROGRAMS))
                self.assertFalse(results.exists())
                variables["LOCPATH"] = "/original/locales"
                stubs["memory_sample"].side_effect = None

                # A change restored by the next call would pass a start/end check.
                for phase, position in (("warmup", 1), ("timed", len(run.PROGRAMS) + 1), ("memory", 1)):
                    measure.json = work / f"{phase}.json"
                    field = "memory_sample" if phase == "memory" else "sample"
                    scheduler["nice"] = 4

                    def shift(*args):
                        scheduler["nice"] = 7 if target.call_count == position else 4
                        return 1024 if phase == "memory" else sample(*args)

                    with self.subTest(phase=phase), patch.object(run, field, side_effect=shift) as target:
                        with self.assertRaisesRegex(ValueError, "Driver scheduling changed"):
                            run.measure(measure)
                        self.assertEqual(target.call_count, position)
                        self.assertFalse(measure.json.exists())

                measure.json = None
                scheduler["nice"] = 4
                run.measure(measure)
                prepared = json.loads((work / "prepared.json").read_bytes())
                measured = json.loads(results.read_bytes())
                self.assertEqual(prepared["runtime"], measured["runtime"])
                self.assertNotIn("driver_scheduler", prepared["runtime"])
                self.assertEqual(measured.get("driver_scheduler"), dict(policy=0, priority=0, nice=4))
                self.assertEqual(measured["cpu_isolation"]["status"], "qualified")
                self.assertTrue(all(s["input_blocks"] == 8 for s in measured["warmup"]))
                self.check_schedule(measured)
                self.assertIn("../interleave.py", prepared["sources"])
                self.assertIn("../sibling_counters.h", prepared["sources"])
                self.assertIn("../rg/isolation.py", prepared["sources"])
                self.assertEqual(set(measured["runtime"]["libraries"]), {"sample", *run.PROGRAMS})
                paths = [call.args[0] for call in libraries.call_args_list]
                self.assertEqual(paths[:len(run.PROGRAMS) + 1],
                                 [work / "sample", *(work / "bin" / name for name in run.PROGRAMS)])


class CheckHostTest(unittest.TestCase):
    def test_linux_arm64_runs_smoke_checks_and_keeps_comparison_gate(self):
        for machine in ("aarch64", "arm64"):
            with (self.subTest(machine=machine),
                  patch("run.platform.system", return_value="Linux"),
                  patch("run.platform.machine", return_value=machine),
                  patch.dict("run.os.environ", {}),
                  patch.multiple(run, qq_build=DEFAULT, check=DEFAULT, prepare=DEFAULT, measure=DEFAULT) as stubs,
                  redirect_stderr(StringIO()) as err):
                programs = {"qq": {}}
                stubs["qq_build"].return_value = programs, {}, {}
                with patch("sys.argv", ["run.py", "check", "--qq", "/compiler/qq"]):
                    run.main()
                work, compiler = stubs["qq_build"].call_args.args
                self.assertEqual(compiler, Path("/compiler/qq"))
                stubs["check"].assert_called_once_with(work, programs)
                for command in (["prepare", "work"], ["measure", "work", "--cpu", "12"]):
                    with patch("sys.argv", ["run.py", *command]), self.assertRaises(SystemExit) as stop:
                        run.main()
                    self.assertEqual(stop.exception.code, 2)
                self.assertEqual(err.getvalue().count("The pilot currently measures Linux x86-64"), 2)
                stubs["prepare"].assert_not_called()
                stubs["measure"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
