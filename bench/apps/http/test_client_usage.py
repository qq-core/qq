"""Check that the client CPU observation stays separate from the server and CSV metrics."""

from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import audit_spread
from check import response_sizes, workload
import load
from report import fmt, summarize
from apps.http import run


class ClientUsageTest(unittest.TestCase):
    def test_capture_and_replay_agree_on_physical_cores_without_counters(self):
        servers, clients = [12, 16], [14, 15]
        masks = ["12-13", "16-17", "14-15", "14,15"]
        hardware = dict(server_cpus=servers, load_cpus=clients, siblings=masks)
        audit_spread.verify_topology(hardware, servers, clients)
        with TemporaryDirectory() as temp:
            out = Path(temp)
            cfg = dict(connections=[64], workers=[1], rounds=12, requests=100_000, smoke=False)
            for bad in (["12,16", "16,12", "14", "15"], ["12", "14-16", "14,15,16", "14-15,16"],
                        ["12-13", "13,16", "14", "15"], ["12", "17", "14", "15"],
                        masks[:-1], [*masks[:-1], None]):
                saved = dict(hardware, siblings=bad)
                run.save(out / "settings.json", dict(cfg, hardware=saved))
                with self.subTest(masks=bad, via="audit"), self.assertRaises(ValueError):
                    audit_spread.verify_topology(saved, servers, clients)
                with self.subTest(masks=bad, via="settings"), self.assertRaises(ValueError):
                    run.read_settings(out)
                if len(bad) == len(masks):
                    with (self.subTest(masks=bad, via="capture"), self.assertRaises(ValueError),
                          patch.object(run.os, "sched_getaffinity", return_value=set(servers + clients)),
                          patch.object(run, "physical", side_effect=bad)):
                        run.hardware(servers, clients)

    def test_two_load_workers_with_or_without_a_sibling_cpu(self):
        siblings = {12: "12,28", 13: "13,29", 28: "12,28", 29: "13,29"}
        masks = ([13], [13, 29])
        with (patch.object(run.os, "sched_getaffinity", return_value=set(siblings)),
              patch.object(run, "physical", side_effect=siblings.get), patch.object(run, "governor")):
            for mask in masks:
                self.assertEqual(run.hardware([12], mask)["load_cpus"], mask)
            for servers, clients in (([12], [13, 28]), ([12, 28], [13]), ([12], [13, 13])):
                with self.subTest(servers=servers, clients=clients), self.assertRaises(ValueError):
                    run.hardware(servers, clients)

        tasks = workload("hot", 0)
        size = response_sizes(tasks, [1], 1).total
        csv = load.HEADER + f"\n0,0,0.0625,0.125,0.125,{size},200\n".encode("ascii")
        usage = dict(wall_ns=125_000_000, user_us=100, system_us=0)
        with (TemporaryDirectory() as temp, patch.object(load, "server", return_value=nullcontext(8888)),
              patch.object(load, "probe", return_value=[1]),
              patch.object(load, "run_client", return_value=(csv, usage)) as client):
            path = Path(temp) / "batch.csv.gz"
            for mask in masks:
                row = load.sample("measure", "qq", [12], "oha", mask, 2, tasks, None, 1, 1, path)
                command, = client.call_args.args
                self.assertEqual(command[:6], ["taskset", "-c", load.cpu_list(mask), "oha", "--worker-threads", "2"])
                self.assertEqual(row["response_bytes"], size)

    def test_replay_retains_explicit_and_implicit_load_worker_counts(self):
        hw = dict(server_cpus=[12], load_cpus=[13, 29], siblings=["12", "13,29", "29,13"])
        cfg = dict(hardware=hw, connections=[64], workers=[1], rounds=12, requests=100_000, smoke=False)
        with TemporaryDirectory() as temp:
            out = Path(temp)
            settings = out / "settings.json"
            settings.write_text(json.dumps(cfg))
            self.assertEqual(run.load_worker_count(run.read_settings(out)), 2)
            settings.write_text(json.dumps(dict(cfg, load_workers=1)))
            self.assertEqual(run.load_worker_count(run.read_settings(out)), 1)
            for count in (0, True, -1, "2", 2.0):
                settings.write_text(json.dumps(dict(cfg, load_workers=count)))
                with self.subTest(count=count), self.assertRaisesRegex(ValueError, "invalid load worker count"):
                    run.read_settings(out)

    def test_client_usage_is_the_delta_for_one_child(self):
        events = []

        def usage(scope):
            self.assertEqual(scope, load.resource.RUSAGE_CHILDREN)
            events.append("usage")
            elapsed = 0 if len(events) == 1 else 1
            return SimpleNamespace(ru_utime=33 + elapsed * .35, ru_stime=5 + elapsed * .15)

        def wall():
            events.append("clock")
            return 12_000_000_000 + (len(events) == 4) * 500_000_000

        def execute(cmd, timeout):
            self.assertEqual((cmd, timeout), (["oha"], 120))
            events.append("run")
            return b"original bytes"

        with (patch.object(load.resource, "getrusage", side_effect=usage),
              patch.object(load.time, "monotonic_ns", side_effect=wall),
              patch.object(load.subprocess, "check_output", side_effect=execute)):
            raw, record = load.run_client(["oha"])
        self.assertEqual(events, ["usage", "clock", "run", "clock", "usage"])
        self.assertEqual(raw, b"original bytes")
        self.assertEqual(record, dict(wall_ns=500_000_000, user_us=350_000, system_us=150_000))

    def test_client_and_startup_ties_round_after_interpolation(self):
        cfg = dict(workers=[1], connections=[64], rounds=12, client_usage=True)
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        common = dict(requests=100_000, span_s=.75, avg_inflight=1.3499999999999999, after_first_wave=99_935,
                      startup_fraction=1 - 99_935 / 100_000, first_wave_ms=.5, max_dial_ms=.1, load_cpus=[1],
                      latency_us=dict.fromkeys(load.PERCENTILES, 10), **dict.fromkeys(load.RSS, 1024))

        def result(wall, skew, cpu, step):
            rows = []
            for r in range(cfg["rounds"]):
                sign = 1 if r % 2 else -1
                usage = dict(wall_ns=wall + sign * skew, user_us=cpu + sign * step, system_us=100_000)
                rows.append(dict(common, id=[r, 64, 1, "qq"], client_usage=usage))
            return next(summarize(manifest, cfg, rows))

        first = result(900_005_000, 21, 600_000, 0)
        second = result(1_000_000_000, 0, 700_750, 10)
        self.assertEqual(fmt(first, "client_wall_ms", 2), "900.00 [900.00–900.01]")
        self.assertEqual(fmt(second, "client_cpu_percent", 2), "80.08 [80.07–80.08]")
        self.assertEqual(fmt(first, "startup_fraction", 2, 100), "0.06 [0.06–0.06]")
        self.assertEqual(fmt(first, "avg_inflight", 1), "1.4 [1.4–1.4]")

    def test_new_rows_reject_missing_or_impossible_usage_and_report_core_share(self):
        stats = dict(wall_ns=1_000_000_000, user_us=500_000, system_us=250_000)
        row = dict.fromkeys(("requests", *load.RSS, "max_dial_ms", "first_wave_ms", "after_first_wave",
                             "avg_inflight", "startup_fraction"), 1)
        row.update(span_s=.75, id=[0, 64, 1, "qq"], latency_us=dict.fromkeys(load.PERCENTILES, 1),
                   load_cpus=[1, 2], client_usage=stats)
        cfg = dict(workers=[1], connections=[64], rounds=1)
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        self.assertNotIn("client_cpu_percent", next(summarize(manifest, cfg, [row])))
        item = next(summarize(manifest, dict(cfg, client_usage=True), [row]))
        self.assertEqual(item["client_cpu_percent"]["median"], 37.5)
        self.assertEqual(item["client_wall_ms"]["median"], 1000)
        for bad in (None, dict(stats, user_us=True), dict(stats, system_us=-1), dict(stats, wall_ns=749_999_999)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid load client usage"):
                load.verify_client_usage(dict(row, client_usage=bad))
        self.assertEqual(load.verify_client_usage(row), stats)

        # Each of the two CPU deltas can round up by less than one microsecond.
        for wall, last in ((1_000_000_000, 2_000_001), (1_000_000_001, 2_000_002)):
            within = dict(wall_ns=wall, user_us=1_500_000, system_us=last - 1_500_000)
            self.assertEqual(load.verify_client_usage(dict(row, client_usage=within)), within)
            over = dict(within, user_us=1_500_001)
            with self.assertRaisesRegex(ValueError, "invalid load client usage"):
                load.verify_client_usage(dict(row, client_usage=over))


if __name__ == "__main__":
    unittest.main()
