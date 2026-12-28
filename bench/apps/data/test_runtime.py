"""Bind the data preparation controls and all samples to one runtime."""
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import DEFAULT, patch

import run


class RuntimeTest(unittest.TestCase):
    def test_changed_runtime_cannot_publish_a_measurement(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            prepare = Namespace(directory=work, rows=10, services=2, seed=139, cdeps=None)
            measure = Namespace(directory=work, cpu=12, rounds=run.BLOCK, json=None)
            results = work / "results.json"
            variables = dict(GOMAXPROCS="1", GOGC="100", LOCPATH="/original/locales")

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

            def sample(work, cpu, name, expected):
                return dict(program=name, ns=1_000_000, peak_kib=1024, involuntary_switches=0)

            with (patch.multiple(run, build=DEFAULT, check=DEFAULT, verify_prepared_qq=DEFAULT,
                                 host=DEFAULT, sample=DEFAULT, memory_sample=DEFAULT) as stubs,
                  patch("run.os.sched_getaffinity", return_value={12}),
                  patch("apps.runtime.os", SimpleNamespace(environ=variables)),
                  patch("apps.runtime.linked_libraries", return_value=[]) as libraries,
                  redirect_stdout(StringIO())):
                stubs["build"].side_effect = build
                stubs["check"].return_value = ["fixture"]
                stubs["host"].return_value = {"cpu": measure.cpu}
                stubs["sample"].side_effect = sample
                stubs["memory_sample"].return_value = 1024
                run.prepare(prepare, Path("qq"))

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

                run.measure(measure)
                prepared = json.loads((work / "prepared.json").read_bytes())
                measured = json.loads(results.read_bytes())
                self.assertEqual(prepared["runtime"], measured["runtime"])
                self.assertEqual(set(measured["runtime"]["libraries"]), {"sample", *run.PROGRAMS})
                paths = [call.args[0] for call in libraries.call_args_list]
                self.assertEqual(paths[:len(run.PROGRAMS) + 1],
                                 [work / "sample", *(work / "bin" / name for name in run.PROGRAMS)])


if __name__ == "__main__":
    unittest.main()
