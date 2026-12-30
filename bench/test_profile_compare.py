"""Compare complete captures across layout, sample, allocation and output changes."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qq_profile import build, compare, report
from test_profile_events import profile as events_capture
from test_qq_profile import receipt


def capture(n, new):
    names = ["qqf_1", "qqf_2", "qqf_3"]
    if new:
        names.reverse()
    frames = {k: dict(image="qq-profiled", symbol=k, file="src/work.qq", name=name, line=offset+int(new))
              for offset, (k, name) in enumerate(zip(names, ["walk", "parse", "emit"]), 1)}
    walk, parse, emit = names
    return dict(schema=report.SCHEMA, method="macos.sample", unit="thread_samples",
                warnings=[], interval_ms=1, requested_seconds=2, build=receipt("native", "d" if new else "c"),
                image_uuid="61616161-6161-6161-6161-616161616161", sample_uuid_verified=True,
                run=dict(elapsed_ns=n, user_ns=n-2, system_ns=2, max_rss_bytes=120-n,
                         stdout_bytes=3, stdout_sha256="f"*64),
                map_builds=[receipt("c11", "d", "-g"), receipt("c11", "e")],
                frames=frames, stacks=[[[walk, walk, parse], n//2], [[walk, emit if new else walk], n-n//2]],
                threads=1, samples=n)


def elf_capture(name, digest):
    target = "x86_64-linux"
    binary = dict(receipt(target, digest), flags=["-t", target, "--profile"])
    key = f"{name}@0x40"
    frame = dict(image="qq-profiled", name=name, symbol=name, file="std/vec.qq", line=96, image_start=64, image_end=80)
    return dict(schema=report.SCHEMA, method="linux.sigprof", unit="cpu_samples", machine="x86_64",
                warnings=[], interval_ms=1, build=binary, map_builds=[], run=capture(10, False)["run"],
                frames={key: frame}, stacks=[[[key, key], 10]], leaf_sites=[[0, 71, 10]], threads=1, samples=10)


def direct(*records, digest="a", machine="x86_64"):
    data = events_capture(False)
    target = machine + "-linux"
    binary = dict(receipt(target, digest), flags=["-t", target, "--profile", "--allocations"])
    data.update(method="direct.allocations", machine=machine, build=binary, map_builds=[], records={})
    for key, name, line, col, calls, size in records:
        row = dict(id=key, name=name, file="work.qq" if line else None, line=line, column=col,
                   calls=calls, alloc_calls=int(bool(size)), realloc_calls=0, requested_bytes=size)
        data["records"][key] = row
    data["allocations"] = {k: sum(r[k] for r in data["records"].values()) for k in build.COUNTERS}
    return data


class Compare(unittest.TestCase):
    def setUp(self):
        self.a, self.b = capture(10, False), capture(20, True)

    def test_moved_function_and_recursion(self):
        result = compare.compare(self.a, self.b, 3)
        rows = {r["name"]: r for r in result["hotspots"]}
        self.assertEqual(rows["walk"]["self"], dict(before=5, after=0, delta=-5, delta_pp=-50))
        self.assertEqual(rows["walk"]["inclusive"], dict(before=10, after=20, delta=10, delta_pp=0))
        self.assertEqual(rows["emit"]["self"]["delta_pp"], 50)
        self.assertEqual(rows["parse"]["self"]["delta_pp"], 0)
        self.assertEqual(result["run"]["cpu_ns"]["delta"], 10)
        self.assertEqual(result["run"]["max_rss_bytes"]["delta"], -10)
        self.assertIsNone(result["variance"])
        self.assertIsNone(result["allocations"])

    def test_source_coverage_includes_runtime_under_recursion_and_ignores_focus(self):
        for profile in (self.a, self.b):
            profile["frames"]["copy"] = dict(image="libc", symbol="copy", name="copy")
        self.a["stacks"] = [[["qqf_1", "qqf_1", "copy"], 3], [["qqf_2"], 6], [["copy"], 1]]
        self.b["stacks"] = [[["qqf_3", "copy"], 12], [["qqf_2"], 4], [["copy"], 4]]
        for focus in ("", "walk", "absent"):
            result = compare.compare(self.a, self.b, 1, focus)
            self.assertEqual(result["source_samples"], dict(before=9, after=16, delta=7, delta_pp=-10))
            self.assertEqual(result["source_leaf_samples"], dict(before=6, after=4, delta=-2, delta_pp=-40))

    def test_direct_generic_number_is_local_to_one_build(self):
        name = "vec.Vec$u64.push"
        a, b = elf_capture(name + "$127", "a"), elf_capture(name + "$145", "b")
        same, = compare.compare(a, a, 2)["hotspots"]
        self.assertEqual(same["name"], name + "$127")
        row, = compare.compare(a, b, 2, "$145")["hotspots"]
        self.assertEqual(row["name"], name)
        self.assertEqual(row["inclusive"], dict(before=10, after=10, delta=0, delta_pp=0))

    def test_exact_deltas_and_missing_counters(self):
        self.a["allocations"] = dict(calls=40, alloc_calls=6, realloc_calls=1, requested_bytes=2**60+1)
        for other in (self.b, dict(self.b, run=dict(self.b["run"], stdout_bytes=4))):
            with self.assertRaisesRegex(ValueError, "instrumentation"):
                compare.compare(self.a, other, 3)
        self.b["allocations"] = dict(calls=35, alloc_calls=3, realloc_calls=0, requested_bytes=2**60)
        r = compare.compare(self.a, self.b, 3)
        self.assertEqual([row["delta"] for row in r["allocations"].values()], [-5, -3, -1, -1])
        self.assertTrue(r["stdout_equal"])
        self.b["run"]["stdout_sha256"] = "e"*64
        with self.assertRaisesRegex(ValueError, "output differs"):
            compare.compare(self.a, self.b, 3)
        self.b["run"]["stdout_sha256"] = "f"*64
        self.b["allocations"]["calls"] = False
        with self.assertRaises(ValueError):
            compare.compare(self.a, self.b, 1)

    def test_offline_cli_and_whole_capture_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp)/"before", Path(tmp)/"after"
            a.write_text(json.dumps(self.a))
            b.write_text(json.dumps(self.b))
            cmd = [sys.executable, "-B", Path(__file__).parent/"qq_profile/run.py", "--compare", a, b,
                   "--json", "--top", "1", "--focus", "walk", "--qq", "missing"]
            walk, = json.loads(subprocess.check_output(cmd))["hotspots"]
            self.assertEqual((walk["name"], walk["self"]["delta_pp"]), ("walk", -50))
            for invalid in [dict(self.b, samples=30), dict(self.b, stacks=[[["unknown"], 20]]),
                            dict(self.b, interval_ms=2), dict(self.b, machine="aarch64"),
                            dict(self.b, unit="cpu_samples"), dict(self.b, schema="qq.profile.v2")]:
                b.write_text(json.dumps(invalid))
                ret = subprocess.run(cmd, capture_output=True)
                self.assertEqual((ret.returncode, ret.stdout), (1, b""), ret)
                self.assertNotIn(b"Traceback", ret.stderr)
                self.assertEqual(json.loads(ret.stderr)["error"], "profile_failed")
            for delta in (dict(stdout_bytes=4), dict(stdout_sha256="e"*64)):
                b.write_text(json.dumps(dict(self.b, run=dict(self.b["run"], **delta))))
                ret = subprocess.run(cmd, capture_output=True)
                self.assertEqual((ret.returncode, ret.stdout), (1, b""))
                error = json.loads(ret.stderr)
                self.assertEqual(error["error"], "output_mismatch")
                self.assertIn("output differs", error["message"])
            b.write_text("{")
            ret = subprocess.run([*cmd[:3], "--report", b, "--json"], capture_output=True)
            self.assertEqual((ret.returncode, ret.stdout), (1, b""))
            self.assertEqual(json.loads(ret.stderr)["error"], "profile_failed")


class AllocationComparison(unittest.TestCase):
    def test_match_moved_and_duplicate_functions_before_ranking(self):
        n = 2**60
        before = direct(("qqf_0", "grow", 9, 1, 3, n+1), ("qqf_1", "parse", 5, 3, 9, 17),
                        ("qqf_2", "parse", 5, 7, 2, 0), ("[outside]", "[outside]", 0, 0, 0, 16))
        after = direct(("qqf_3", "grow", 11, 1, 3, n), ("qqf_2", "parse", 5, 3, 9, 1),
                       ("qqf_1", "parse", 5, 7, 5, 16), ("qqf_4", "copy", 8, 1, 1, 16), digest="b")
        result = compare.compare(before, after, 4)
        self.assertIsNone(result["samples"])
        self.assertNotIn("source_samples", result)
        self.assertNotIn("source_leaf_samples", result)
        self.assertIsNone(result["variance"])
        self.assertEqual(result["allocations"]["requested_bytes"]["delta"], -1)
        self.assertEqual([(r["name"], r["column"], r["requested_bytes"]["delta"]) for r in result["hotspots"]],
                         [("parse", 7, 16), ("copy", 0, 16), ("[outside]", 0, -16), ("parse", 3, -16)])
        change = compare.compare(before, after, 1, "qqf_3")
        grow, = change["hotspots"]
        self.assertEqual(grow["requested_bytes"], dict(before=n+1, after=n, delta=-1))
        self.assertEqual(change["allocations"], result["allocations"])

    def test_validate_unselected_rows_and_build_identity(self):
        row = ("qqf_0", "run", 9, 1, 2, 123)
        before = direct(row)
        for edit in (dict(calls=True), dict(alloc_calls=0), dict(inclusive_requested_bytes=123),
                     dict(id="qqf_2"), dict(column=-1), dict(self_ns=0), dict(requested_bytes=124)):
            bad = direct(row)
            bad["records"]["qqf_0"].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                compare.compare(before, bad, 1, "missing")
        c11 = events_capture(False)
        for bad in (dict(before, instrument="run"), dict(before, samples=0), dict(before, map_builds=c11["map_builds"]),
                    dict(before, run=dict(before["run"], user_ns=2**64-1)),
                    dict(before, build=dict(before["build"], flags=["--profile"])),
                    direct(row, machine="aarch64"), c11):
            with self.assertRaises(ValueError):
                compare.compare(before, bad, 1)
        with self.assertRaisesRegex(ValueError, "instrument"):
            compare.compare(c11, dict(c11, instrument="q"), 1)
        with self.assertRaisesRegex(ValueError, "output differs"):
            compare.compare(c11, dict(c11, run=dict(c11["run"], stdout_bytes=4)), 1)

    def test_offline_cli_keeps_direct_and_c11_distinct(self):
        cmd = [sys.executable, "-B", Path(__file__).parent/"qq_profile/run.py", "--qq", "missing"]
        with tempfile.TemporaryDirectory() as tmp:
            saved, folded = Path(tmp)/"saved", Path(tmp)/"folded"
            for data in (direct(("qqf_0", "walk", 4, 8, 1, 16)), events_capture(False)):
                saved.write_text(json.dumps(data))
                replay = [*cmd, "--report", saved, "--focus", "walk", "--top", "1"]
                result = json.loads(subprocess.check_output([*replay, "--json"]))
                self.assertEqual(result["totals"]["requested_bytes"], 16)
                c11 = data["method"] == "c11.allocations"
                self.assertEqual("inclusive_requested_bytes" in result, c11)
                self.assertEqual(b"incl bytes" in subprocess.check_output(replay), c11)
                diff = [*cmd, "--compare", saved, saved, "--focus", "walk"]
                changed, = json.loads(subprocess.check_output([*diff, "--json"]))["hotspots"]
                self.assertEqual(changed["requested_bytes"], dict(before=16, after=16, delta=0))
                self.assertIn(b"walk", subprocess.check_output(diff))
                ret = subprocess.run([*replay, "--folded", folded], capture_output=True)
                self.assertEqual((ret.returncode, ret.stdout, folded.exists()), (1, b"", False))
            for token in ("NaN", "-Infinity", "Infinity", "1e400"):
                saved.write_text('{"unused":' + token + ',' + json.dumps(data)[1:])
                ret = subprocess.run(replay, capture_output=True)
                self.assertEqual((ret.returncode, ret.stdout), (1, b""))
                self.assertIn(b"non-finite", ret.stderr)


class ReceiptMetadata(unittest.TestCase):
    def test_validate_counts_and_verified_flag_in_every_build(self):
        limit = 2**64-1
        invalid = dict(artifact_bytes=limit+1, bounds_proved=-1, bounds_retained=True,
                       reachable_extern_count="0", verified_syscalls=limit+1, backend_verified=1)
        for data in (capture(10, False), events_capture(False), direct(("qqf_0", "walk", 4, 8, 1, 16))):
            for receipt in (data["build"], *data["map_builds"]):
                receipt.update(artifact_bytes=limit, bounds_proved=0, bounds_retained=limit,
                               reachable_extern_count=0, verified_syscalls=limit, backend_verified=True,
                               extension={"version": 2})
                compare.compare(data, data, 1)
                for field, bad in invalid.items():
                    with self.subTest(method=data["method"], flags=receipt["flags"], field=field):
                        allowed = receipt[field]
                        try:
                            receipt[field] = bad
                            with self.assertRaisesRegex(ValueError, field):
                                compare.compare(data, data, 1, "unmatched")
                        finally:
                            receipt[field] = allowed


if __name__ == "__main__":
    unittest.main()
