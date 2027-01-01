"""Check HTTP sibling admission against the request span and saved topology."""

from functools import partial
import gzip
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import load
import report
from check import ReplySizes
from apps.http import run, sibling_activity as activity
from apps import sibling_snapshot

NS = 1_000_000_000
HW = dict(server_cpus=[12, 14], load_cpus=[13, 29], siblings=["12,28", "14,30", "13,29", "13,29"])
CFG = {**dict(hardware=HW, client_usage=True, load_workers=1, control_requests=1), activity.CLOCK_TICKS: 100}


def sample(index=0, *, span=1.0, busy=0, runtime=0, cpu=28, arm="qq", connections=64):
    offset = 3 * NS * index
    window = [offset + n for n in (1, 2, 3, 3 + 2 * NS, 4 + 2 * NS, 5 + 2 * NS)]
    initial = 100 * index
    counters = {str(cpu): [initial, offset, initial + busy, offset + runtime]}
    return dict(id=[index, connections, 1, arm], server_cpus=[12], load_cpus=[13, 29],
                span_s=span, client_usage=dict(wall_ns=2 * NS), **{
                    activity.EVIDENCE: dict(window_ns=window, counters=counters)})


class SiblingActivityTest(unittest.TestCase):
    def test_shared_load_core_is_active_and_server_worker_prefix_selects_the_monitors(self):
        groups = activity.topology(HW)
        self.assertEqual(activity.monitored(groups, [12], [13, 29]), [28])
        self.assertEqual(activity.monitored(groups, [12, 14], [13, 29]), [28, 30])
        self.assertEqual(activity.monitored(groups, [12], [13]), [28, 29])
        for masks in (["12,28", "14,30", "13,29", "29"], ["12,14,28", "12,14,28", "13,29", "13,29"]):
            with self.subTest(masks=masks), self.assertRaisesRegex(ValueError, "sibling topology|shared physical core"):
                activity.topology(dict(HW, siblings=masks))

    def test_counter_replay_requires_recorded_load_and_control_counts(self):
        # One worker can use both load CPUs. Inferring the count would change the reported workload.
        for key in ("load_workers", "control_requests"):
            saved = CFG.copy()
            del saved[key]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "load worker and control request counts"):
                activity.assess(saved, [sample()])

    def test_linux_counters_skip_idle_iowait_and_guest(self):
        proc = "\ncpu 20 20 20 20 20 20 20 20\ncpu28 1 2 3 500 400 4 5 6 99 100\n"
        for version in (15, 16, 17, 18):
            sched = f"version {version}\ntimestamp 30\ncpu28 0 0 0 0 0 0 71 700 300\n"
            with self.subTest(version=version), patch.object(Path, "read_text", side_effect=[proc, sched]):
                if version == 18:
                    with self.assertRaisesRegex(ValueError, "unsupported Linux schedstat"):
                        activity.snapshot([28])
                else:
                    start, end, values = activity.snapshot([28])
                    self.assertLessEqual(start, end)
                    self.assertEqual(values, {28: [21, 71]})
        with self.assertRaisesRegex(ValueError, "missing Linux sibling counters"):
            sibling_snapshot.counters(proc, [28, 30], sibling_snapshot.BUSY_FIELDS)

    def test_batch_limits_use_reply_span_and_ties_are_admitted(self):
        exact = activity.assess(CFG, [sample(busy=5, runtime=50_000_000)])
        self.assertEqual(exact["samples_over_limit"], [])
        self.assertEqual(set(exact["groups_over_limit"]),
                         {"all", "server qq", "64 connections", "qq workers=1 connections=64"})
        for busy, runtime in ((6, 0), (0, 50_000_001)):
            with self.subTest(busy=busy, runtime=runtime):
                result = activity.assess(CFG, [sample(busy=busy, runtime=runtime)])
                self.assertEqual(result["samples_over_limit"], [dict(index=0, cpus=[28])])

    def test_csv_span_keeps_exact_sibling_limits(self):
        csv = load.HEADER + b"\n0.141,0,0.001,0.002,0.2,1,200\n"
        span = load.metrics(csv, 1, 1, ReplySizes(1, 1, 1))["span_s"]
        # At 100 Hz one busy tick is exactly 5% of this batch. The aggregate limit is 1%.
        for runtime, over in ((2_000_000, False), (2_000_001, True)):
            result = activity.assess(CFG, [sample(span=span, runtime=runtime)])
            self.assertEqual(bool(result["groups_over_limit"]), over)
        self.assertEqual(activity.assess(CFG, [sample(span=span, busy=1)])["samples_over_limit"], [])

    def test_aggregate_connection_and_server_limits_survive_pooling(self):
        rows = [sample(busy=1, runtime=11_000_000), sample(1, runtime=9_000_000, arm="hyper", connections=512)]
        result = activity.assess(CFG, rows)
        self.assertEqual(result["samples_over_limit"], [])
        self.assertEqual(result["groups_over_limit"],
                         {"server qq": [28], "64 connections": [28], "qq workers=1 connections=64": [28]})
        for row in rows:
            row[activity.EVIDENCE]["counters"]["28"][-1] -= 1
        rows[0][activity.EVIDENCE]["counters"]["28"][-1] -= 999_999
        self.assertEqual(activity.assess(CFG, rows)["groups_over_limit"], {})

    def test_quiet_workers_cannot_mask_one_report_row(self):
        rows = [sample(runtime=18_000_000), sample(1)]
        rows[1]["id"][2] = 2
        rows[1]["server_cpus"].append(14)
        rows[1][activity.EVIDENCE]["counters"]["30"] = [0, 0, 0, 0]
        result = activity.assess(CFG, rows)
        self.assertEqual(result["samples_over_limit"], [])
        self.assertEqual(result["groups_over_limit"], {"qq workers=1 connections=64": [28]})

    def test_missing_wrong_cpu_overlapping_and_decreasing_observations_are_refused(self):
        missing = sample()
        missing.pop(activity.EVIDENCE)
        wrong_cpu = sample(1, cpu=29)
        overlap = sample(1)
        overlap[activity.EVIDENCE]["window_ns"] = sample()[activity.EVIDENCE]["window_ns"]
        decreases = sample(1)
        decreases[activity.EVIDENCE]["counters"]["28"] = [10, 10, 10, 10]
        for row, error in ((missing, "missing HTTP sibling"), (wrong_cpu, "Wrong sibling CPUs"),
                           (overlap, "nonoverlapping load command"), (decreases, "decreased between batches")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                activity.assess(CFG, [sample(runtime=100), row])
        self.assertIsNone(activity.assess({}, [missing]))
        with self.assertRaisesRegex(ValueError, "unexpected HTTP sibling observations"):
            activity.assess({}, [sample()])

    def test_json_marks_pilots_and_smoke_without_relaxing_strict_replay(self):
        for rounds, servers, cpu, status, vmhwm, wait4, end, consistent in (
            (1, 4, "exceeded", "smoke", 512, 512, 512, True),
            (9, 4, "passed", "pilot", None, 512, 512, False),
            (12, 1, "passed", "pilot", 512, None, 512, False),
            (12, 4, "missing", "pilot", 512, 512, None, False),
            (12, 4, "no_unused_siblings", "qualified", 512, 508, 512, False),
            (12, 4, "passed", "qualified", 508, 512, 512, False),
            (12, 4, "passed", "pilot", None, 512, 512, False),
            (12, 4, "passed", "qualified", 516, None, 512, False),
            (12, 4, "passed", "qualified", 516, 512, None, False),
            (12, 4, "passed", "qualified", 516, 512, 512, True),
        ):
            with self.subTest(rounds=rounds, servers=servers, cpu=cpu), TemporaryDirectory() as tmp:
                out = Path(tmp)
                names = ["qq", "hyper", "nethttp", "fasthttp"][:servers]
                run.save(out / "build.json", dict(arms=dict.fromkeys(names)))
                run.save(out / "controls.json", {name + "-1": "a" * 64 for name in names})
                requests = 12_000 if rounds == 1 else 100_000
                cfg = dict(CFG, build=report.digest(out / "build.json"), workers=[1], connections=[64],
                           profile="hot", requests=requests, rounds=rounds, control_requests=rounds, smoke=rounds == 1)
                cfg["runtime"] = dict(libraries={name: [] for name in [*names, "measure", "oha"]},
                                      settings_sha256="d" * 64)
                cfg["inputs"] = []
                for i in range(rounds):
                    path = run.inputs(out, i)
                    path.write_bytes(str(i).encode())
                    cfg["inputs"].append(run.digest(path))
                cfg["oha"] = dict(version=load.WINDOW_CLIENT, sha256="e" * 64)
                if rounds == 12:
                    cfg["window_ms"] = [250, 750]
                if cpu == "missing":
                    del cfg["load_workers"]
                    del cfg[activity.CLOCK_TICKS]
                if cpu == "no_unused_siblings":
                    cfg["hardware"] = dict(HW, siblings=["12", "14", "13,29", "13,29"])
                run.save(out / "settings.json", cfg)
                (out / "samples.ndjson").touch()
                run.save(out / "complete.json", run.seal(out, rounds * servers))
                argv = ["report.py", tmp, tmp, "--json"]
                rows = []
                for i in range(rounds * servers):
                    path = run.raw_file(out, i)
                    path.write_bytes(str(i).encode())
                    row = sample(i, busy=6 if cpu == "exceeded" else 0)
                    if cpu in ("no_unused_siblings", "missing"):
                        del row[activity.EVIDENCE]
                    rows.append(dict(row, raw_sha256=run.digest(path), vmhwm_kib=vmhwm, peak_kib=wait4, end_kib=end))
                metrics = [dict(name=name, workers=1) for name in names]
                with (patch("sys.argv", argv), patch("sys.stdout", new_callable=StringIO) as stdout,
                      patch.object(report, "verify"), patch.object(report, "verify_rows", return_value=rows),
                      patch.object(report, "summarize", return_value=metrics)):
                    report.main()
                    block = 4 if servers == 4 else 1
                    expected = dict(status=status, cpu_isolation=cpu, rounds=rounds, requests=requests, profile="hot",
                                    servers=servers, block_size=block, balanced=rounds % block == 0,
                                    load_cpus=[13, 29], load_physical_cores=1,
                                    load_workers=2 if cpu == "missing" else 1,
                                    peak_rss_consistent=consistent)
                    if rounds == 12:
                        expected["window_ms"] = [250, 750]
                    self.assertEqual(json.loads(stdout.getvalue()),
                                     [dict(row, server_cpus=[12], comparison=expected) for row in metrics])
                    argv.append("--require-isolation")
                    if status == "qualified":
                        report.main()
                        if consistent:
                            self.check_client_identity(out, cfg, rounds * servers, argv)
                            self.check_replaced_inputs(out, cfg, rounds * servers, argv)
                        # A complete log from an older launcher lacks the runtime identities.
                        del cfg["runtime"]
                        run.save(out / "settings.json", cfg)
                        run.save(out / "complete.json", run.seal(out, rounds * servers))
                        argv.pop()
                        with patch("sys.stdout", new_callable=StringIO) as legacy:
                            report.main()
                        self.assertEqual(json.loads(legacy.getvalue())[0]["comparison"]["status"], "pilot")
                        argv.append("--require-isolation")
                        with self.assertRaisesRegex(ValueError, "runtime"):
                            report.main()
                    elif expected["balanced"] and servers > 1 and cpu == "passed":
                        with self.assertRaisesRegex(ValueError, "Missing server VmHWM"):
                            report.main()
                    else:
                        with self.assertRaisesRegex(ValueError, "balanced full|no HTTP sibling"):
                            report.main()

    def check_client_identity(self, out, cfg, count, argv):
        # The completion record and the dynamic libraries can still agree after losing the client identity.
        ordinary = dict(cfg)
        ordinary.pop("window_ms")
        client = ordinary.pop("oha")
        for record in (None, {"version": client["version"]}, dict(client, sha256="g" * 64),
                       dict(client, version=" "), dict(client, version=1)):
            settings = dict(ordinary, oha=record) if record is not None else ordinary
            run.save(out / "settings.json", settings)
            run.save(out / "complete.json", run.seal(out, count))
            for command in (argv, argv[:-1]):
                with (self.subTest(record=record, strict=command == argv), patch("sys.argv", command),
                      patch("sys.stdout", new_callable=StringIO) as text):
                    with self.assertRaisesRegex(ValueError, "load generator"):
                        report.main()
                    self.assertEqual(text.getvalue(), "")

    def check_replaced_inputs(self, out, cfg, count, argv):
        def replace_settings(folder):
            saved = run.read_settings(folder)
            changed = dict(saved)
            del changed["oha"]
            run.save(out / "settings.json", changed)
            run.save(out / "complete.json", run.seal(out, count))
            return saved

        def restore_settings(folder):
            run.save(out / "settings.json", dict(cfg, oha=dict(cfg["oha"], sha256="f" * 64)))
            saved = run.read_settings(folder)
            run.save(out / "settings.json", cfg)
            return saved

        def replace_completion(*args, **kwargs):
            run.save(out / "complete.json", dict(run.seal(out, count), count=float(count)))
            return "stale comparison"

        cases = (("read_settings", replace_settings), ("read_settings", restore_settings),
                 ("markdown", replace_completion))
        for hook, effect in cases:
            run.save(out / "settings.json", cfg)
            run.save(out / "complete.json", run.seal(out, count))
            command = argv if hook == "read_settings" else [arg for arg in argv if arg != "--json"]
            with (self.subTest(effect=effect.__name__), patch("sys.argv", command), patch.object(report, hook, effect),
                  patch("sys.stdout", new_callable=StringIO) as text):
                with self.assertRaisesRegex(ValueError, "completion record|settings.json"):
                    report.main()
                self.assertEqual(text.getvalue(), "")

        run.save(out / "complete.json", run.seal(out, count))
        command = [arg for arg in argv if arg != "--json"]

        def replace_batch(*args, **kwargs):
            path.write_bytes(b"other run")
            return "stale comparison"

        for path in (run.raw_file(out, 0), run.inputs(out, 0), run.raw_file(out, count)):
            prior = path.read_bytes() if path.exists() else None
            with (self.subTest(file=path.name), patch("sys.argv", command),
                  patch.object(report, "markdown", replace_batch), patch("sys.stdout", new_callable=StringIO) as text):
                try:
                    with self.assertRaisesRegex(ValueError, "batch files changed|CSV set"):
                        report.main()
                    self.assertEqual(text.getvalue(), "")
                finally:
                    if prior is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(prior)

    def test_post_load_counter_failure_preserves_returned_csv(self):
        from contextlib import nullcontext
        rows = load.HEADER + b"\n0,0,0.01,0.02,0.03,8,200\n"
        units = dict(wall_ns=2 * NS, user_us=100_000, system_us=1_000)
        with TemporaryDirectory() as tmp:
            raw = Path(tmp) / "0000.csv.pending"
            probe = partial(activity.observe, cpus=[28])
            with (patch.object(load, "server", return_value=nullcontext(8080)),
                  patch.object(load, "probe", return_value=[]),
                  patch.object(load, "run_client", return_value=(rows, units)),
                  patch.object(activity, "snapshot", side_effect=[(0, 1, {28: [0, 0]}), OSError("late counters")])):
                with self.assertRaisesRegex(OSError, "late counters"):
                    load.sample("measure", "qq", [12], "oha", [13, 29], 2, ((), ()), raw, 1, 4, raw,
                                observe_client=probe)
            self.assertEqual(gzip.decompress(raw.read_bytes()), rows)

    def test_interrupted_guarded_capture_cannot_resume(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "window-active.json"
            marker.write_text("{}\n")
            raw = root / "0000.csv.pending"
            raw.write_bytes(b"completed load output")
            args = ["run.py", str(root / "build"), str(root), "--server-cpus", "12",
                    "--load-cpus", "13", "29", "--resume"]
            with patch("sys.argv", args), self.assertRaisesRegex(ValueError, "interrupted measurement window"):
                run.main()
            self.assertTrue(marker.exists())
            self.assertEqual(raw.read_bytes(), b"completed load output")


if __name__ == "__main__":
    unittest.main()
