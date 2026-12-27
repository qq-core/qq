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

from run import BLOCK, TIERS, order, read_rounds, report, runtime_identity, write_rows


class RuntimeTest(unittest.TestCase):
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
                pages = {"byte": 100}
                samples = [dict(name=name, ns=1, peak_kib=None, involuntary_switches=0,
                                input_blocks=0, pages=100, resident=100) for name in programs]
                cohort = {"runtime": runtime, "rounds": {"byte": BLOCK}}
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
            pages = {"byte": 100, "repo": 100, "page_size": 4096}
            info = dict(vs_rg=True, programs=dict.fromkeys(programs), corpus={"cache_pages": pages})
            prepared = json.dumps(info).encode()
            (work / "prepared.json").write_bytes(prepared)
            library = dict(name="libexample.so", path="/original-host/libexample.so", sha256="a" * 64, bytes=80)
            runtime = dict(settings_sha256="b" * 64, libraries={"qq": [library], "rg": [], "sample": []})
            cohort = dict(runtime=runtime, prepared_sha256=sha256(prepared).hexdigest(),
                          host={"pagesize": 4096, "cpus": [12, 13]}, rounds=dict.fromkeys(TIERS, BLOCK))
            rows = []
            for index in range(BLOCK):
                samples = [dict(name=name, ns=1000000, peak_kib=800, involuntary_switches=0,
                                input_blocks=0, pages=100, resident=100) for name in order(programs, index)]
                row = dict(cohort=cohort, index=index, mode="byte", query="literal", cache="warm",
                           samples=samples, vmhwm_kib=dict.fromkeys(programs, 900))
                rows.append(json.dumps(row))
            (work / "runs/byte-literal-warm.jsonl").write_text("\n".join(rows) + "\n")
            coverage = {"byte": dict(programs=list(programs), workers=2)}
            write_rows(work / "runs/coverage.json", [dict(cohort=cohort, tiers=coverage)])
            args = SimpleNamespace(work=work, tier="byte", query="literal", cache="warm")
            with patch("run.verify") as verify, patch("run.runtime_identity", side_effect=AssertionError(
                    "offline report queried the live loader")), redirect_stdout(io.StringIO()):
                report(args)
            verify.assert_called_once_with(work, info, check_link_inputs=False)
            summary = json.loads((work / "summary-byte-literal-warm.json").read_bytes())
            self.assertEqual(summary["cohort"]["runtime"], runtime)
            self.assertEqual({row["name"]: row["median_ms"] for row in summary["results"]},
                             dict.fromkeys(programs, 1.0))


if __name__ == "__main__":
    unittest.main()
