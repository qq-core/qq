"""Reject impossible HTTP/1.1 traces even when their aggregate metrics match."""

from collections import Counter
from contextlib import nullcontext
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audit_spread
from check import bodies, reply_bounds, totals, workload
from load import HEADER, sample
from apps.http import run


def csv(rows, sizes, *, first_delay=None):
    lines = []
    for (t, dial, duration), size in zip(rows, sizes, strict=True):
        delay = first_delay if first_delay is not None and not lines else duration
        lines.append(f"{t / 1000},0,{dial / 1000},{delay / 1000},{duration / 1000},{size},200".encode("ascii"))
    return b"\n".join([HEADER, *lines]) + b"\n"


class LoadContractTest(unittest.TestCase):
    def test_audit_replays_the_bytes_checked_against_the_completion_record(self):
        out = Path(self.enterContext(TemporaryDirectory()))
        log = out / "samples.ndjson"
        run.save(out / "build.json", {"arms": {}})
        run.save(out / "settings.json", {"build": run.digest(out / "build.json")})
        run.save(out / "controls.json", {})
        run.save(log, {"requests": 100_000})
        run.save(out / "complete.json", run.seal(out, 1))
        read = Path.read_bytes

        def replace_after_read(path):
            data = read(path)
            if path == log:
                run.save(log, {"requests": 200_000})
            return data

        with patch.object(Path, "read_bytes", replace_after_read):
            *_, rows = audit_spread.read_capture(out, out)
        self.assertEqual(rows, [{"requests": 100_000}])
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            audit_spread.read_capture(out, out)
        log.write_bytes(log.read_bytes().rstrip())
        run.save(out / "complete.json", run.seal(out, 1))
        with self.assertRaisesRegex(ValueError, "incomplete sample log"):
            audit_spread.read_capture(out, out)

    def test_audit_distinguishes_booleans_counts_and_latency_measurements(self):
        tasks = workload("hot", 0)
        expected = run.response_sizes(tasks, [1], 1)
        data = csv([(0, 0.001, 0.001)], [expected.total])
        path = Path(self.enterContext(TemporaryDirectory())) / "batch.csv.gz"
        path.write_bytes(gzip.compress(data, mtime=0))
        row = dict(run.metrics(data, 1, 1, expected), hits=[1], raw_sha256=run.digest(path))
        audit_spread.replay_csv(path, row, tasks)
        # A one-microsecond reply gives 1.0 for both p99.9 and average requests in flight.
        changes = dict(latency_us={**row["latency_us"], "p99.9": True}, avg_inflight=True, connections=True,
                       response_bytes=float(expected.total), after_first_wave=False, after_last_dial=False)
        for key, value in changes.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                audit_spread.replay_csv(path, dict(row, **{key: value}), tasks)

    def test_request_times_share_one_nanosecond_clock(self):
        tasks = workload("hot", 0)
        expected = run.response_sizes(tasks, [1], 1)
        path = Path(self.enterContext(TemporaryDirectory())) / "batch.csv.gz"

        def record(start="1.118", dns="0", dial="1e-9", delay="2e-9", elapsed="3e-9"):
            fields = f"{start},{dns},{dial},{delay},{elapsed},{expected.total},200"
            return HEADER + b"\n" + fields.encode("ascii") + b"\n"

        def replay(data, row):
            compressed = gzip.compress(data, mtime=0)
            path.write_bytes(compressed)
            saved = dict(row, hits=[1], raw_sha256=sha256(compressed).hexdigest(), csv_sha256=sha256(data).hexdigest())
            return audit_spread.replay_csv(path, saved, tasks)

        # 1 s + 118 ms and 1,118 ms round to adjacent doubles.
        native = record(start="1.1179999999999999")
        row = run.metrics(native, 1, 1, expected)
        direct = run.metrics(record(), 1, 1, expected)
        self.assertNotEqual(row["csv_sha256"], direct["csv_sha256"])
        self.assertEqual(row["trace_sha256"], direct["trace_sha256"])
        self.assertEqual(replay(record(), row), row["relative_trace_sha256"])
        shifted = record(start="0.118")
        earlier = run.metrics(shifted, 1, 1, expected)
        self.assertNotEqual(row["trace_sha256"], earlier["trace_sha256"])
        self.assertEqual(replay(shifted, earlier), row["relative_trace_sha256"])
        for key in ("trace_sha256", "relative_trace_sha256"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "request trace hash"):
                replay(shifted, dict(earlier, **{key: "0" * 64}))

        # A positive quarter nanosecond used to count as a dial that rounded to zero.
        for data in (record(start="1.1180000001"), record(dns="0.5e-9"), record(dial="0.25e-9"),
                     record(delay="1.5e-9"), record(elapsed="3.1e-9")):
            with self.subTest(data=data, phase="capture"), self.assertRaisesRegex(ValueError, "nanosecond"):
                run.metrics(data, 1, 1, expected)
            with self.subTest(data=data, phase="audit"), self.assertRaisesRegex(ValueError, "nanosecond"):
                replay(data, row)

    def test_reply_threshold_below_the_fixed_body_width(self):
        self.assertEqual(reply_bounds([0, 0, 1], [0, 0, 1], -1), (0, 0, 0, 0))

    def test_reply_size_counts_allow_interleaving_and_reject_impossible_frequencies(self):
        tasks = workload("hot", 0)
        account, region, units = tasks[0]
        requests, connections = 1_000, 2
        ranks = range(1, requests + 1)

        def sizes(region_ranks):
            return [len(totals(account, region, 23 + a * units, 89 + r * units))
                    for a, r in zip(ranks, region_ranks, strict=True)]

        sequential = sizes(ranks)
        # Request 1 waits before updating its region while the second connection reuses the socket.
        interleaved = sizes([48, *range(1, 48), *range(49, requests + 1)])
        self.assertNotEqual(Counter(sequential), Counter(interleaved))
        rows = [(0, 1, 97), (1, 1, 1), *((2 * i, 0, 1) for i in range(2, requests))]
        with (TemporaryDirectory() as temp, patch("load.server", return_value=nullcontext(8888)),
              patch("load.probe", return_value=[requests]), patch("load.run_client") as client):
            out = Path(temp)
            raw = run.raw_file(out, 0)
            server_cpus, load_cpus = [12], [13]
            data = bodies(tasks, "hot")
            input_hash = sha256(data).hexdigest()
            run.inputs(out, 0).write_bytes(data)
            cfg = dict(profile="hot", hardware=dict(server_cpus=server_cpus, load_cpus=load_cpus),
                       inputs=[input_hash], requests=requests, client_usage=True)
            manifest = dict(arms=dict(qq=dict(binary_sha256="a" * 64)))
            job = (0, connections, 1, "qq")

            def capture(data, wall_ns=2_000_000_000):
                client.return_value = data, dict(wall_ns=wall_ns, user_us=100, system_us=0)
                return sample("measure", "qq", server_cpus, "oha", load_cpus, 1,
                              tasks, None, connections, requests, raw)

            def replay(result):
                row = dict(result, id=job, started="2026-01-01T00:00:00+00:00", binary_sha256="a" * 64,
                           input_sha256=input_hash, vmhwm_kib=None, peak_kib=None, end_kib=None)
                (out / "samples.ndjson").write_text(json.dumps(row) + "\n")
                return run.verify_rows(out, cfg, manifest, [job], full=True)

            def swap(i, j):
                changed = sequential[:]
                changed[i], changed[j] = changed[j], changed[i]
                return changed

            # The long first request can update after the fifth one.
            for valid in (sequential, interleaved, swap(0, 4)):
                result = capture(csv(rows, valid))
                self.assertEqual(result["response_bytes"], sum(sequential))
                self.assertEqual(len(replay(result)), 1)
                audit_spread.replay_csv(raw, result, tasks)
            # The full span fits. Including the delay before the first request, the last reply must fit too.
            # The earliest request finishes last.
            delayed = [(10_000, 1, 2_003), *((start + 10_000, dial, length) for start, dial, length in rows[1:])]
            shifted = csv(delayed, sequential)
            limit = 12_003_000_000
            result = capture(shifted, limit)
            replay(result)
            audit_spread.replay_csv(raw, result, tasks)
            legacy = result.copy()
            usage = legacy.pop("client_usage")
            audit_spread.replay_csv(raw, legacy, tasks)
            over = dict(usage, user_us=limit // 1000, system_us=2)
            for bad in (dict(wall_ns=limit), dict(usage, user_us=True), dict(usage, user_us=0), over):
                changed = dict(result, client_usage=bad)
                with self.subTest(usage=bad, phase="audit"), self.assertRaisesRegex(ValueError, "client usage"):
                    audit_spread.replay_csv(raw, changed, tasks)
                with self.subTest(usage=bad, phase="replay"), self.assertRaisesRegex(ValueError, "client usage"):
                    replay(changed)
            result["client_usage"]["wall_ns"] -= 1
            with self.subTest(phase="audit"), self.assertRaisesRegex(ValueError, "last reply"):
                audit_spread.replay_csv(raw, result, tasks)
            with self.subTest(phase="replay"), self.assertRaisesRegex(ValueError, "last reply"):
                replay(result)
            with self.subTest(phase="capture"), self.assertRaisesRegex(ValueError, "last reply"):
                capture(shifted, limit - 1)

            # Moving a byte between replies 48 and 49 preserves every individual threshold bound.
            # It would still require more short counters than exist across the two fields.
            def transfer(first):
                changed = sequential[:]
                changed[first] -= 1
                changed[first + 1] += 1
                return changed

            # Only 51 account counters and 47 region counters fit three digits.
            # This distribution meets the byte bounds but needs 99 such counters.
            excess = [62] + [64] * 98 + [65] * 44 + [66] * 761 + [67] * 96
            # The 57 fixed bytes need opposite counter parities for an even length.
            # 522 accounts and 526 regions have odd widths, so 4 to 952 replies must be even.
            few = [62] + [63] * 3 + [65] * 565 + [66] + [67] * 430
            many = [62] + [64] * 94 + [65] + [66] * 859 + [67] * 45

            def reject(trace, valid, impossible, **options):
                result = capture(csv(trace, valid, **options))
                self.assertEqual(len(replay(result)), 1)
                audit_spread.replay_csv(raw, result, tasks)
                # Replay also checks older captures with just the file hashes.
                result.pop("trace_sha256")
                result.pop("relative_trace_sha256")
                self.assertEqual(sum(impossible), sum(sequential))
                self.assertEqual((min(impossible), max(impossible)), (min(sequential), max(sequential)))
                changed = csv(trace, impossible, **options)
                compressed = gzip.compress(changed, mtime=0)
                raw.write_bytes(compressed)
                result.update(csv_sha256=sha256(changed).hexdigest(), raw_sha256=sha256(compressed).hexdigest())
                counts = Counter(impossible)
                with self.subTest(counts=counts, phase="audit"), self.assertRaisesRegex(ValueError, "reply size"):
                    audit_spread.replay_csv(raw, result, tasks)
                with self.subTest(counts=counts, phase="replay"), self.assertRaisesRegex(ValueError, "reply size"):
                    replay(result)
                with self.subTest(counts=counts, phase="capture"), self.assertRaisesRegex(ValueError, "reply size"):
                    capture(changed)

            # Neither swap changes the histogram. Request 2 finishes before five updates can
            # start, and request 6 starts after four replies have finished.
            for impossible in (transfer(4), transfer(47), excess, few, many, swap(1, 4), swap(0, 5)):
                reject(rows, sequential, impossible)
            # The first request cannot update before dialing or after receiving the first byte.
            # At exactly 8 ms, either it or request 5 can update first.
            late = [(0, 90, 97), *rows[1:]]
            reject(late, [sequential[45], *sequential[:45], *sequential[46:]], sequential)
            reject(rows, sequential, swap(0, 4), first_delay=2)
            tied = [(0, 8, 97), *rows[1:]]
            for valid in (sequential, swap(0, 4)):
                result = capture(csv(tied, valid, first_delay=8))
                self.assertEqual(len(replay(result)), 1)
                audit_spread.replay_csv(raw, result, tasks)

            # Only one of the first five account updates reaches 100. Either reply 4
            # or 5 can use it at 9 ms, but reply 6 cannot contribute until 10 ms.
            connections = 4
            job = (0, connections, 1, "qq")
            burst = [*rows[:2], (4, 1, 7), (6, 1, 3), *rows[4:]]
            reject(burst, swap(3, 4), swap(3, 5))

            # Replies 3 and 4 overlap both short requests. Reply 5 still finishes before
            # request 6 starts, so a single pair cannot return 63 bytes followed by 62.
            span = [(0, 1, 2), (2, 1, 2), (4, 1, 12), (6, 1, 10), *rows[4:]]
            reject(span, sequential, swap(3, 5))

            # At 56 ms the six widest replies among 52 updates can total at most 384 bytes.
            # Swapping the last 64 with the 65 needs 385, though each size alone still fits.
            connections = 8
            job = (0, connections, 1, "qq")
            mixed = [(i, int(i < connections), 8) for i in range(44)]
            mixed += [(52, 0, 4)] * 6 + [(52, 0, 9)] * 2 + [(57, 0, 3), *rows[53:]]
            valid = sequential[:44] + [64] * 6 + [63, 63, 65] + sequential[53:]
            impossible = valid.copy()
            impossible[49], impossible[52] = impossible[52], impossible[49]
            reject(mixed, valid, impossible)

    def test_decrease_needs_enough_updates_on_two_pairs(self):
        tasks = [(10, 10, 789), (11, 11, 464)]
        expected = run.response_sizes(tasks, [3, 2], 5)
        _, _, pairs = audit_spread.expected_sizes(tasks, [3, 2], 5)
        rows = [(2 * i, int(i == 0), 1) for i in range(5)]

        def audit(sizes):
            updates = [(size, 2 * i, 2 * i + 1) for i, size in enumerate(sizes)]
            audit_spread.verify_order("two pairs", pairs, updates)

        # Each pair starts at 65 bytes. Both 67 and 66 need at least two updates.
        for verify in (audit, lambda sizes: run.metrics(csv(rows, sizes), 1, 5, expected)):
            verify([65, 67, 65, 66, 67])
            with self.assertRaisesRegex(ValueError, "reply size decrease"):
                verify([65, 67, 66, 65, 67])

    def test_starts_on_dial_and_reply_boundaries_count_in_both_replays(self):
        tasks = workload("hot", 0)
        account, region, units = tasks[0]
        # The second connection finishes dialing at 150 ms and receives its first reply at 300 ms.
        # The first can be reused just before, at and just after both boundaries.
        rows = [(0, 1, 10), (100, 50, 200), *((t, 0, 1) for t in (149, 150, 151, 299, 300, 301))]
        sizes = [len(totals(account, region, 23 + i * units, 89 + i * units)) for i in range(1, len(rows) + 1)]
        usage = dict(wall_ns=302_000_000, user_us=100, system_us=0)
        with (TemporaryDirectory() as temp, patch("load.server", return_value=nullcontext(8888)),
              patch("load.probe", return_value=[len(rows)]),
              patch("load.run_client", return_value=(csv(rows, sizes), usage))):
            path = Path(temp) / "batch.csv.gz"
            row = sample("measure", "qq", [12], "oha", [13], 1, tasks, None, 2, len(rows), path)
            self.assertEqual((row["after_last_dial"], row["after_first_wave"]), (5, 2))
            self.assertEqual((row["first_wave_ms"], row["startup_fraction"]), (300, 0.75))
            audit_spread.replay_csv(path, row, tasks)
            for field, message in (("after_last_dial", "dial count"), ("after_first_wave", "wave count")):
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                    audit_spread.replay_csv(path, dict(row, **{field: row[field] - 1}), tasks)

    def test_invalid_traces_with_matching_aggregate_metrics(self):
        tasks = workload("hot", 0)
        account, region, units = tasks[0]
        width = len(totals(account, region, 23 + units, 89 + units))
        parallel = [(0, 1, 10), (1, 1, 10), (10, 0, 1), (50, 0, 1)]
        reuse = [(0, 1, 3), (3, 0, 1), (6, 1, 8), (50, 0, 1)]
        sizes = [width] * 4
        cases = (
            (parallel, [*parallel[:2], (2, 0, 1), parallel[-1]], sizes, "overlapping requests"),
            (reuse, [reuse[0], (2, 0, 1), *reuse[2:]], sizes, "idle connection"),
            (parallel, parallel, [width, width, width - 1, width + 1], "reply length"),
        )
        with (TemporaryDirectory() as temp, patch("load.server", return_value=nullcontext(8888)),
              patch("load.probe", return_value=[4]), patch("load.run_client") as client):
            path = Path(temp) / "batch.csv.gz"

            def capture(raw):
                client.return_value = raw, dict(wall_ns=51_000_000, user_us=100, system_us=0)
                return sample("measure", "qq", [12], "oha", [13], 1, tasks, None, 2, 4, path)

            for valid, invalid, changed_sizes, message in cases:
                row = capture(csv(valid, sizes))
                audit_spread.replay_csv(path, row, tasks)
                raw = csv(invalid, changed_sizes)
                compressed = gzip.compress(raw, mtime=0)
                changed = dict(row, csv_sha256=sha256(raw).hexdigest(), raw_sha256=sha256(compressed).hexdigest())
                with self.subTest(check=message, phase="capture"), self.assertRaisesRegex(ValueError, message):
                    capture(raw)
                self.assertEqual(gzip.decompress(path.read_bytes()), raw)
                path.write_bytes(compressed)
                with self.subTest(check=message, phase="replay"), self.assertRaisesRegex(ValueError, message):
                    audit_spread.replay_csv(path, changed, tasks)

    def test_control_digests_require_equal_lowercase_sha256_values(self):
        with TemporaryDirectory() as temp:
            out = Path(temp)
            path = out / "controls.json"
            args = out, ["qq", "hyper"], [1]
            def audit(folder, names, workers):
                audit_spread.verify_controls(audit_spread.read(folder / "controls.json"), names, workers)

            for verify in (run.verify_controls, audit):
                for value in (None, "A" * 64, "a" * 63, "a" * 64 + "\n"):
                    path.write_text(json.dumps(dict.fromkeys(("qq-1", "hyper-1"), value)))
                    with self.subTest(verify=verify.__module__, value=value):
                        with self.assertRaisesRegex(ValueError, "invalid control digest"):
                            verify(*args)
                path.write_text(json.dumps({"qq-1": "a" * 64, "hyper-1": "b" * 64}))
                with self.assertRaisesRegex(ValueError, "mismatch|differ"):
                    verify(*args)
                path.write_text(json.dumps(dict.fromkeys(("qq-1", "hyper-1"), "a" * 64)))
                verify(*args)

    def test_server_affinity_around_client_and_capture_retention(self):
        import os
        import load

        if os.listdir not in os.supports_fd or os.open not in os.supports_dir_fd:
            self.skipTest("requires directory file descriptors")
        root = Path(self.enterContext(TemporaryDirectory()))
        proc = os.open(root, os.O_RDONLY)
        self.addCleanup(os.close, proc)
        for tid in ("10", "11", "12"):
            (root / "task" / tid).mkdir(parents=True)
        leader = root / "task/10/status"
        helper = root / "task/11/status"
        # The server uses CPUs 14 and 35. One helper uses only CPU 14 and the other has already exited.
        leader.write_bytes(b"Cpus_allowed:\t00000008,00004000\n")
        helper.write_bytes(b"Cpus_allowed:\t00004000\n")
        cpus = [14, 35]
        load.check_affinity(proc, "10", cpus)
        with self.assertRaisesRegex(ValueError, "leader"):
            load.check_affinity(proc, "12", cpus)
        for bad in (b"", b"0", b"1,4000", b"4000\nCpus_allowed:\t4000"):
            helper.write_bytes(b"Cpus_allowed:\t" + bad + b"\n")
            with self.subTest(mask=bad), self.assertRaisesRegex(ValueError, "affinity"):
                load.check_affinity(proc, "10", cpus)

        def client(cmd):
            helper.write_bytes(b"Cpus_allowed:\t0000c000\n")
            return b"client output", {}

        for phase in ("before", "after"):
            raw = root / phase
            helper.write_bytes(b"Cpus_allowed:\t00008000\n" if phase == "before" else b"Cpus_allowed:\t00004000\n")
            with (self.subTest(phase=phase), patch("load.subprocess.Popen"), patch("load.port_line", return_value=8888),
                  patch("load.server_process", return_value=nullcontext((proc, "10"))), patch("load.probe"),
                  patch("load.run_client", side_effect=client) as command,
                  self.assertRaisesRegex(ValueError, "affinity")):
                sample("measure", "qq", cpus, "oha", [15], 1, workload("hot", 0), None, 1, 1, raw)
            self.assertEqual(command.call_count, int(phase == "after"))
            if phase == "after":
                self.assertEqual(gzip.decompress(raw.read_bytes()), b"client output")
            else:
                self.assertFalse(raw.exists())


if __name__ == "__main__":
    unittest.main()
