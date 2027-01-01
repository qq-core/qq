"""Check replay against a balanced ledger with known quartiles and output bytes."""

import copy
from hashlib import sha256
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from apps.gzip.commands import inline_stage, python_codec
from apps.gzip.measurements import MIB, WILLIAMS, balance_block, schedule, schedule_kind
from apps.gzip.report import replay
from apps.runtime import capture_runtime
from verify_receipts import COUNTERS


CORPUS = 240 * MIB
NATIVE_AND_FLATE2 = ("flate2-rust-backend", "zlib-ng-native")


def recorded(operation="decompress", rounds=12, *, schema=1, arms=("zlib-ng-native",), external_python=False):
    names = ("qq", "gzip", *arms)
    kind = WILLIAMS if schema == 1 else schedule_kind(len(names))
    block = balance_block(len(names), kind)
    original = dict(path="/corpus", bytes=CORPUS, sha256="a" * 64)
    compressed = dict(path="/archive", bytes=91 * MIB, sha256="b" * 64)
    decode = operation == "decompress"
    safety = {field: 0 for field in ("root_unsafe_blocks", "root_uses_mem", "root_extern",
                                    "ownership_errors", "possible_leaks", "disproved")}
    receipt = dict(schema=1, compiler="0.8.21", target="native", release=True, backend_verified=False,
                   bounds_proved=13, bounds_retained=12, reachable_trust_count=7, **dict.fromkeys(COUNTERS, 0),
                   artifact_bytes=150, source_sha256="c" * 64, artifact_sha256="d" * 64, reachable_extern_count=0)
    build = dict(argv=["/qq", "build", "--release", "--receipt", "/qq-gzip.json", "-o", "/qq-gzip",
                       "/repo/bench/apps/gzip/main.qq"],
                 receipt=receipt, safety=safety, compiler_sha256="e" * 64)
    rows = []
    for i, ordered in enumerate(schedule(names, rounds, kind), -1):
        row = []
        for name in ordered:
            sample = dict(program=name, output_bytes=CORPUS if decode else 100 * MIB,
                          output_sha256=original["sha256"] if decode else "f" * 64)
            if i < 0:
                sample["vmhwm_kib"] = None
            else:
                sample["wall_ns"] = 100 + 4 * i
            row.append(sample)
        rows.append(row)
    metrics = dict(output_bytes=CORPUS if decode else 100 * MIB, q1_wall_ns=111.0, median_wall_ns=122.0,
                   q3_wall_ns=133.0, bytes_per_second=1e9 * CORPUS / 122, vmhwm_kib=None)
    timed = compressed if decode else original
    programs = {}
    for name in names:
        binary, output, path = f"/{name}", f"/{name}.out", timed["path"]
        if name == "gzip":
            args = ["-dc", "--", path] if decode else ["-n", "-6", "-c", "--", path]
        elif name.startswith("python-"):
            binary = "/python"
            if external_python and name == "python-zlib-ng":
                args = ["-BI", "/zlib-ng.py", path, output, "6"]
            else:
                script = python_codec(name.removeprefix("python-"), 6, decode, decoder="members")
                args = ["-B", "-c", script, path, output]
        else:
            args = ["-d", path, output, str(CORPUS)] if decode else [path, output, "6"]
        programs[name] = dict(argv=[binary, *args], output=output, stdout=name == "gzip")
    hashes = {name: sha256(job["argv"][0].encode()).hexdigest() for name, job in programs.items()}
    hashes["qq"] = receipt["artifact_sha256"]
    if external_python:
        hashes["zlib-ng-cli"] = "f" * 64
    report = dict(schema=schema, operation=operation, profile="file", input=original, timed_input=timed,
                  level=None if decode else 6, tools={"gzip": "gzip 1.13"},
                  programs=programs, sha256=hashes, runner_fsync=False,
                  atomic_gnu="zlib-ng-native" in names or external_python,
                  block_size=block, balanced=rounds % block == 0, qq=build, warmup=rows[0], rounds=rows[1:],
                  summary={name: metrics.copy() for name in names} if rounds >= 9 else None)
    if schema == 2:
        report["schedule"] = kind
        report["sha256"]["measure"] = "e" * 64
    return report


class GzipReportTest(unittest.TestCase):
    def test_saved_mount_identity(self):
        report = recorded(schema=2)
        expected = replay(report)
        mount = dict(mount_id=41, device="8:1", filesystem="ext4", vfs_options=["rw", "relatime"])
        report["storage"] = dict(input=mount, timed_input=None, output=dict(mount))
        self.assertEqual(replay(report), expected)
        mount["super_options_sha256"] = "a" * 64
        self.assertEqual(replay(report), expected)
        for invalid in (None, True, "a" * 63, "data=ordered"):
            with self.subTest(invalid=invalid):
                mount["super_options_sha256"] = invalid
                with self.assertRaisesRegex(ValueError, "invalid gzip mount metadata"):
                    replay(report)

    def test_replay_uses_recorded_order_and_saved_samples(self):
        report = json.loads(json.dumps(recorded(), sort_keys=True))
        self.assertEqual(replay(report), dict(operation="decompress", rounds=12, balanced=True,
                                             median_qq_over_reference_time={"gzip": 1.0, "zlib-ng-native": 1.0},
                                             summary=report["summary"]))
        compression = recorded("compress")
        compression["rounds"][0][0]["output_sha256"] = "c" * 64
        self.assertEqual(replay(compression)["summary"]["qq"]["output_bytes"], 100 * MIB)
        self.assertIsNone(replay(recorded(rounds=3))["summary"])

    def test_native_labels_need_distinct_executables(self):
        for operation in ("compress", "decompress"):
            with self.subTest(operation=operation):
                report = recorded(operation, schema=2, arms=NATIVE_AND_FLATE2)
                report["sha256"]["flate2-rust-backend"] = report["sha256"]["zlib-ng-native"]
                message = "flate2-rust-backend and zlib-ng-native use the same executable"
                with self.assertRaisesRegex(ValueError, message):
                    replay(report)

    def test_replay_requires_distinct_files_for_decode(self):
        for schema in (1, 2):
            data = recorded(schema=schema)
            archive = data["timed_input"]["path"]
            for path in (archive, "/." + archive, "/" + archive, "original"):
                data["input"]["path"] = path
                with self.subTest(schema=schema, path=path), self.assertRaisesRegex(ValueError, "input path"):
                    replay(data)
            data = recorded(schema=schema)
            for path in ("/." + archive, "/tmp/.." + archive, "/./qq.out", "/", "/result\0", "/dev/shm/gnu.out"):
                data["programs"]["gzip"]["output"] = path
                with self.subTest(schema=schema, path=path), self.assertRaisesRegex(ValueError, "output path"):
                    replay(data)

    def test_command_paths_and_interpreter_identity(self):
        for schema in (1, 2):
            for operation in ("compress", "decompress"):
                data = recorded(operation, schema=schema, arms=NATIVE_AND_FLATE2)
                jobs = data["programs"]
                jobs["flate2-rust-backend"]["argv"][0] = jobs["zlib-ng-native"]["argv"][0]
                with self.subTest(schema=schema, op=operation), self.assertRaisesRegex(ValueError, "executable"):
                    replay(data)
                data = recorded(operation, schema=schema)
                jobs = data["programs"]
                jobs["gzip"]["output"] = jobs["qq"]["argv"][0]
                with self.subTest(schema=schema, op=operation), self.assertRaisesRegex(ValueError, "output path"):
                    replay(data)
        data = recorded("compress", schema=2, arms=("python-zlib-ng",), external_python=True)
        data["programs"]["gzip"]["output"] = data["programs"]["python-zlib-ng"]["argv"][2]
        with self.subTest(script=True), self.assertRaisesRegex(ValueError, "output path"):
            replay(data)

        for other_path in (False, True):
            data = recorded(schema=2, arms=("python-zlib", "python-zlib-ng"))
            if other_path:
                data["programs"]["python-zlib-ng"]["argv"][0] = "/other/python"
            else:
                data["sha256"]["python-zlib-ng"] = "9" * 64
            with self.subTest(other_path=other_path), self.assertRaisesRegex(ValueError, "interpreter"):
                replay(data)

    def test_four_arm_transition_schedule_replays_one_complete_cycle(self):
        legacy = recorded(arms=NATIVE_AND_FLATE2)
        self.assertTrue(replay(legacy)["balanced"])
        report = json.loads(json.dumps(recorded(schema=2, arms=NATIVE_AND_FLATE2), sort_keys=True))
        self.assertEqual(report["block_size"], 12)
        self.assertTrue(replay(report)["balanced"])
        partial = recorded(rounds=8, schema=2, arms=NATIVE_AND_FLATE2)
        self.assertFalse(replay(partial)["balanced"])
        partial["balanced"] = True
        with self.assertRaisesRegex(ValueError, "invalid round count or balance"):
            replay(partial)
        report["warmup"] = legacy["warmup"]
        with self.assertRaisesRegex(ValueError, "warmup order mismatch"):
            replay(report)

    def test_replay_checks_generator_and_deflate_sizes(self):
        for profile, size in (("file", 200 * MIB - 1), ("mixed", CORPUS + 1), ("other", CORPUS)):
            report = recorded("compress")
            report["profile"] = profile
            report["input"]["bytes"] = size
            with self.assertRaisesRegex(ValueError, "corpus"):
                replay(report)
        report = recorded()
        report["timed_input"]["bytes"] = 1
        with self.assertRaisesRegex(ValueError, "archive"):
            replay(report)
        report = recorded("compress")
        for row in (report["warmup"], *report["rounds"]):
            for sample in row:
                if sample["program"] == "gzip":
                    sample["output_bytes"] = 100
        report["summary"]["gzip"]["output_bytes"] = 100
        with self.assertRaisesRegex(ValueError, "archive"):
            replay(report)

    def test_replay_separates_the_size_gate_from_compression_timing(self):
        sizes = {"qq": 999900, "gzip": 990000, "flate2-rust-backend": 1010000, "zlib-ng-native": 989999}
        report = recorded("compress", schema=2, arms=NATIVE_AND_FLATE2)

        def set_sizes():
            for row in (report["warmup"], *report["rounds"]):
                for sample in row:
                    sample["output_bytes"] = sizes[sample["program"]]
            for name, size in sizes.items():
                report["summary"][name]["output_bytes"] = size

        set_sizes()
        result = replay(report)
        self.assertEqual(result["summary"], report["summary"])
        gate = result["size_comparison"]
        self.assertEqual(gate["limit_percent"], 1)
        self.assertFalse(gate["all_references_within_limit"])
        expected = {
            "gzip": dict(qq_minus_reference_bytes=9900, qq_relative_pct=1.0, within_limit=True),
            "flate2-rust-backend": dict(qq_minus_reference_bytes=-10100, qq_relative_pct=-1.0, within_limit=True),
            "zlib-ng-native": dict(qq_minus_reference_bytes=9901, qq_relative_pct=990100 / 989999, within_limit=False),
        }
        self.assertEqual(gate["references"], expected)
        sizes["zlib-ng-native"] = 990000
        set_sizes()
        self.assertTrue(replay(report)["size_comparison"]["all_references_within_limit"])
        self.assertNotIn("size_comparison", replay(recorded("compress", rounds=8, schema=2, arms=NATIVE_AND_FLATE2)))

    def test_replay_rejects_counts_outside_i64(self):
        largest = (1 << 63) - 1
        for size in (largest, largest + 1, 10**400):
            with self.subTest(output_bytes=size):
                report = recorded("compress", schema=2, arms=NATIVE_AND_FLATE2)
                for row in (report["warmup"], *report["rounds"]):
                    for sample in row:
                        if sample["program"] == "qq":
                            sample["output_bytes"] = size
                report["summary"]["qq"]["output_bytes"] = size
                if size == largest:
                    self.assertEqual(replay(report)["summary"]["qq"]["output_bytes"], largest)
                else:
                    with self.assertRaisesRegex(ValueError, "output identity mismatch"):
                        replay(report)

        report = recorded(schema=2, arms=NATIVE_AND_FLATE2)
        report["rounds"][0][0]["wall_ns"] = largest + 1
        with self.assertRaisesRegex(ValueError, "invalid timing sample"):
            replay(report)

    def test_partial_block_replays_without_showing_comparison_medians(self):
        report = recorded(rounds=9, schema=2, arms=NATIVE_AND_FLATE2)
        expected = dict(operation="decompress", rounds=9, balanced=False, summary=None)
        report["summary"] = None
        self.assertEqual(replay(report), expected)

        # A report written by the earlier runner can include the exact partial summary.
        metrics = dict(output_bytes=CORPUS, q1_wall_ns=108.0, median_wall_ns=116.0, q3_wall_ns=124.0,
                       bytes_per_second=1e9 * CORPUS / 116, vmhwm_kib=None)
        report["summary"] = {name: metrics.copy() for name in report["programs"]}
        self.assertEqual(replay(report), expected)
        report["summary"]["qq"]["q3_wall_ns"] += 1
        with self.assertRaisesRegex(ValueError, "summary differs"):
            replay(report)

    def test_replay_checks_the_permissions_of_each_publication(self):
        report = recorded(schema=2, arms=NATIVE_AND_FLATE2)
        legacy = replay(report)
        report["output_umask"] = "0077"
        for row in (report["warmup"], *report["rounds"]):
            for sample in row:
                sample["output_mode"] = "0600"
        self.assertEqual(replay(report), legacy)
        report["output_umask"] = "0022"
        with self.assertRaisesRegex(ValueError, "output umask"):
            replay(report)
        report["output_umask"] = "0077"
        sample = report["rounds"][-1][-1]
        sample["output_mode"] = "0644"
        with self.assertRaisesRegex(ValueError, "output mode"):
            replay(report)
        del sample["output_mode"]
        with self.assertRaisesRegex(ValueError, "output mode"):
            replay(report)

    def test_saved_runtime_is_checked_without_live_libraries(self):
        report = recorded(schema=2, arms=("python-zlib",))
        legacy = replay(report)
        report["sha256"].update(runtime="d" * 64, **{"module-zlib": "e" * 64})
        lib = dict(name="libz.so.1", path="/original/host/libz.so.1", bytes=123, sha256="a" * 64)
        libraries = dict.fromkeys(report["programs"], [])
        libraries["module-zlib"] = [lib]
        report["runtime"] = dict(libraries=libraries, settings_sha256="b" * 64)
        self.assertEqual(replay(report), legacy)
        lib["path"] = "libz.so.1"
        with self.assertRaisesRegex(ValueError, "Invalid recorded runtime"):
            replay(report)
        lib["path"] = "/original/host/libz.so.1"
        del libraries["module-zlib"]
        with self.assertRaisesRegex(ValueError, "Invalid recorded runtime"):
            replay(report)

    def test_archived_commands_match_the_workload_and_publication_mode(self):
        original = recorded("compress", schema=2, arms=NATIVE_AND_FLATE2)
        for field, value, error in (("level", 9, "command mismatch"),
                                    ("atomic_gnu", False, "publication settings"),
                                    ("runner_fsync", True, "publication settings")):
            with self.subTest(field=field):
                report = copy.deepcopy(original)
                report[field] = value
                with self.assertRaisesRegex(ValueError, error):
                    replay(report)
        original["programs"]["flate2-rust-backend"]["argv"][-1] = "9"
        with self.assertRaisesRegex(ValueError, "command mismatch for flate2-rust-backend"):
            replay(original)
        decoded = recorded(schema=1)
        decoded["programs"]["qq"]["argv"][-1] = "241"
        with self.assertRaisesRegex(ValueError, "command mismatch for qq"):
            replay(decoded)

    def test_release_paths_preserve_archived_copies(self):
        report = recorded("compress", schema=2)
        build, timed = report["qq"]["argv"], report["programs"]["qq"]["argv"]
        timed[0] = "/relocated/qq-gzip"
        self.assertEqual(replay(report)["summary"], report["summary"])
        report["sha256"]["commands"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "timed qq executable differs from release output"):
            replay(report)
        timed[0] = build[6]
        self.assertEqual(replay(report)["summary"], report["summary"])
        for index, value, error in (
            (7, "/other/main.qq", "release source path"),
            (7, "bench/apps/gzip/main.qq", "release source path"),
            (7, "/repo/../bench/apps/gzip/main.qq", "release source path"),
            (4, "/unrelated.json", "release receipt path"),
        ):
            with self.subTest(value=value):
                changed = copy.deepcopy(report)
                changed["qq"]["argv"][index] = value
                with self.assertRaisesRegex(ValueError, error):
                    replay(changed)
        report["sha256"]["commands"] = None
        with self.assertRaisesRegex(ValueError, "invalid recorded gzip command identity"):
            replay(report)

    def test_replay_keeps_the_target_of_the_canonical_release(self):
        data = recorded(schema=2)
        proof = data["qq"]["receipt"]
        for target in ("x86_64-linux", "aarch64-linux", "aarch64"):
            with self.subTest(target=target):
                proof["target"] = target
                self.assertEqual(replay(data)["summary"], data["summary"])
                self.assertEqual(proof["target"], target)
        proof["target"] = "wasm32-wasi"
        with self.assertRaisesRegex(ValueError, "release receipt mismatch"):
            replay(data)

    def test_replay_checks_graph_counts_and_unverified_release(self):
        data = recorded(schema=2)
        expected = replay(data)
        data["qq"]["safety"].update(ok=True, extern=0, reachable_trust_count=7, reachable_extern_count=0)
        self.assertEqual(replay(data), expected)
        for field, value in (("verified_functions", 1), ("bounds_retained", 12.0), ("compiler", ""),
                             ("reachable_trust_count", 8)):
            with self.subTest(field=field), patch.dict(data["qq"]["receipt"], {field: value}):
                with self.assertRaises(ValueError):
                    replay(data)
        del data["qq"]["safety"]["reachable_trust_count"]
        with self.assertRaisesRegex(ValueError, "reachable_trust_count"):
            replay(data)

    def test_replay_requires_zero_reachable_externs(self):
        report = recorded(schema=2)
        self.assertEqual(replay(report)["summary"], report["summary"])
        for invalid in (1, False, 0.0, None):
            with self.subTest(invalid=invalid):
                report["qq"]["receipt"]["reachable_extern_count"] = invalid
                with self.assertRaisesRegex(ValueError, "release receipt mismatch"):
                    replay(report)

    def test_replay_cli_rejects_ambiguous_receipt_json(self):
        raw = json.dumps(recorded(schema=2))
        raw = raw.replace('"reachable_extern_count": 0', '"reachable_extern_count": 1, "reachable_extern_count": 0')
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(raw)
            mode = "-BO" if sys.flags.optimize else "-B"
            runner = Path(__file__).with_name("report.py")
            result = subprocess.run([sys.executable, mode, runner, path], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate JSON field", result.stderr)

    def test_replay_rejects_codec_groups_the_runner_cannot_measure(self):
        cases = (
            ((), False),
            (("flate2-rust-backend",), False),
            (("zlib-ng-native", "python-zlib"), False),
            (("zlib-ng-native", "python-zlib-ng"), True),
            (("python-zlib-ng", "python-zlib"), True),
            (("python-cramjam",), False),
        )
        for schema in (1, 2):
            for arms, external_python in cases:
                with self.subTest(schema=schema, arms=arms, external_python=external_python):
                    report = recorded("compress", schema=schema, arms=arms, external_python=external_python)
                    with self.assertRaisesRegex(ValueError, "invalid gzip codec cohort"):
                        replay(report)

    def test_python_inline_commands_allow_legacy_and_staged_outputs(self):
        arms = ("python-zlib", "python-zlib-ng")
        for schema in (1, 2):
            report = recorded("compress", schema=schema, arms=arms)
            self.assertEqual(replay(report)["summary"], report["summary"])
        report["atomic_inline"] = report["atomic_gnu"] = True
        for name in arms:
            program = report["programs"][name]
            program["argv"][-1] = str(inline_stage(Path(program["output"])))
        self.assertEqual(replay(report)["summary"], report["summary"])
        for field, value, error in (("atomic_gnu", False, "publication settings"),
                                    ("atomic_inline", False, "inline publication settings")):
            with self.subTest(field=field):
                changed = copy.deepcopy(report)
                changed[field] = value
                with self.assertRaisesRegex(ValueError, error):
                    replay(changed)
        argv = report["programs"]["python-zlib-ng"]["argv"]
        argv[3] = python_codec("zlib-ng", 9, False)
        with self.assertRaisesRegex(ValueError, "command mismatch for python-zlib-ng"):
            replay(report)
        argv[3] = python_codec("zlib-ng", 6, False)
        argv[-1] = report["programs"]["python-zlib-ng"]["output"]
        with self.assertRaisesRegex(ValueError, "command mismatch for python-zlib-ng"):
            replay(report)

    def test_zlib_decoders_match_the_same_runner_and_publication_mode(self):
        arms = ("python-zlib", "python-zlib-ng")
        for staged, alternate, invalid in ((False, "single", "bounded"), (True, "bounded", "single")):
            report = recorded(schema=2, arms=arms)
            if staged:
                report["atomic_inline"] = report["atomic_gnu"] = True
                for name in arms:
                    job = report["programs"][name]
                    job["argv"][-1] = str(inline_stage(Path(job["output"])))
            self.assertEqual(replay(report)["summary"], report["summary"])

            def set_scripts(first, second):
                for name, decoder in zip(arms, (first, second)):
                    codec = name.removeprefix("python-")
                    report["programs"][name]["argv"][3] = python_codec(codec, 6, True, decoder=decoder)

            set_scripts(alternate, alternate)
            self.assertEqual(replay(report)["summary"], report["summary"])
            for pair in ((invalid, invalid), (alternate, "members"), ("members", alternate)):
                set_scripts(*pair)
                with self.assertRaisesRegex(ValueError, "command mismatch"):
                    replay(report)

    def test_external_python_uses_only_the_recorded_script_command(self):
        for schema in (1, 2):
            report = recorded("compress", schema=schema, arms=("python-zlib-ng",), external_python=True)
            self.assertEqual(replay(report)["summary"], report["summary"])
        report["programs"]["python-zlib-ng"]["argv"][-2] = "/different.out"
        with self.assertRaisesRegex(ValueError, "command mismatch for python-zlib-ng"):
            replay(report)

    def test_dependency_probe_uses_the_timed_environment(self):
        result = subprocess.CompletedProcess(["ldd", "/bin/tool"], 0, "statically linked\n", "")
        launch = {"PATH": "/usr/bin", "QQ_STD": "/app/std"}
        with patch("apps.flagship.subprocess.run", return_value=result) as probe:
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/ambient/first"}):
                first = capture_runtime({"gzip": "/bin/tool"}, cwd="/app/work", env=launch)
                probe.assert_called_once_with(["ldd", "/bin/tool"], cwd=Path("/app/work"), text=True,
                                              capture_output=True, timeout=20, env=dict(launch, LC_ALL="C"))
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/ambient/second"}):
                second = capture_runtime({"gzip": "/bin/tool"}, cwd="/app/work", env=launch)
                changed = capture_runtime({"gzip": "/bin/tool"}, cwd="/app/work",
                                          env=dict(launch, LD_LIBRARY_PATH="/timed/lib"))
        self.assertEqual(first, second)
        self.assertNotEqual(first["settings_sha256"], changed["settings_sha256"])

    def test_wrong_output_order_memory_and_summary_fail(self):
        original = recorded()
        for field, value, error in (("output_sha256", "f" * 64, "qq output mismatch"),
                                    ("vmhwm_kib", 300, "qq invalid timing sample"),
                                    ("program", "gzip", "round 7 order mismatch")):
            with self.subTest(field=field):
                report = copy.deepcopy(original)
                report["rounds"][6][0][field] = value
                with self.assertRaisesRegex(ValueError, error):
                    replay(report)
        invalid = copy.deepcopy(original)
        invalid["programs"]["qq"] = None
        with self.assertRaisesRegex(ValueError, "invalid program record"):
            replay(invalid)
        original["summary"]["qq"]["median_wall_ns"] += 1
        with self.assertRaisesRegex(ValueError, "summary differs"):
            replay(original)


if __name__ == "__main__":
    unittest.main()
