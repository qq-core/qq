"""Offline comparison with changed code layout, sample totals and child output."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qq_profile import compare, report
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

    def test_exact_deltas_and_missing_counters(self):
        self.a["allocations"] = dict(calls=40, alloc_calls=6, realloc_calls=1, requested_bytes=2**60+1)
        with self.assertRaisesRegex(ValueError, "instrumentation"):
            compare.compare(self.a, self.b, 3)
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


if __name__ == "__main__":
    unittest.main()
