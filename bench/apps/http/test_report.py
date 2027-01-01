"""Check latency replay and memory reporting."""
import unittest

from check import ReplySizes
from load import HEADER, RSS, metrics
from report import AFTER_FIRST_REPLIES, MIN_AFTER_FIRST_REPLIES
from report import fmt, markdown, summarize


def batch(remaining, late=False):
    rows = [HEADER.decode("ascii")]

    def row(start, connect, duration):
        rows.append(f"{start / 32},0,{connect / 32},{duration / 32},{duration / 32},1,200")

    row(0, 0.125, 0.25)
    row(0.125, 0.125, 4 if late else 3.875)
    for i in range(12):
        row(0.25 + i * 0.25, 0, 0.25)
    row(3.5, 0, 0.5 if late else 0.75)
    # The start at the cutoff and the penultimate start both contribute to the upper tail.
    # The penultimate reply finishes after the final request starts.
    for i in range(remaining):
        duration = 0.125 if i < 10 else 0.75 if i == remaining - 2 else 0.0625
        row(4 + i * 0.25, 0, duration)
    count = len(rows) - 1
    return "\n".join(rows).encode("ascii"), 2, count, ReplySizes(count, 1, 1)


def decimal_cutoff_batch(count):
    rows = [HEADER, b"0.1,0,0.01,0.01,0.2,1,200"]
    for i in range(count):
        start = 300_000_000 + 25_000 * i
        duration = "0.00001" if i <= 10 else "0.000001"
        rows.append(f"0.{start:09d},0,0,0,{duration},1,200".encode("ascii"))
    return b"\n".join(rows) + b"\n"


class PrecisionTest(unittest.TestCase):
    def test_identical_latencies_and_exact_half_request_rate(self):
        count = 12_000
        cfg = dict(workers=[1], connections=[64], rounds=1, window_ms=[2, 54])
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        # Keep the span at 61,440,000 ns regardless of the duration of the final request.
        for ns, expected in [(10_050, "10.0"), (10_150, "10.2")]:
            with self.subTest(ns=ns):
                lines = [HEADER]
                for i in range(count):
                    start = min(10_000 + 5_120 * i, 61_450_000 - ns)
                    dial = int(i < 64)
                    line = f"0.{start:09d},0,0.{dial:09d},0.{ns:09d},0.{ns:09d},1,200"
                    lines.append(line.encode("ascii"))
                row = metrics(b"\n".join(lines), 64, count, ReplySizes(count, 1, 1),
                              window_ms=cfg["window_ms"], after_first_replies=True)
                row.update(row.pop("first_replies"), id=[0, 64, 1, "qq"], **dict.fromkeys(RSS, 1024))
                result, = summarize(manifest, cfg, [row], after_first_replies=True)
                self.assertEqual((result["p999_with_setup"], result["p999_requests"]), (64, count))
                self.assertEqual(result["p99.9"], result[AFTER_FIRST_REPLIES])
                self.assertEqual(result["p99.9"], result["established_window"]["p999_us"])
                self.assertEqual(result["p99.9"]["median"], ns / 1_000)
                self.assertEqual(fmt(result, "p99.9", 1), expected)
                self.assertEqual(result["rps"]["median"], 195_312.5)
                self.assertEqual(fmt(result, "rps"), "195,312")


class FirstRepliesTest(unittest.TestCase):
    def test_replay_keeps_cutoff_start_and_drain_completions(self):
        count = MIN_AFTER_FIRST_REPLIES + 3
        data = batch(count)
        sample = metrics(*data, after_first_replies=True)
        self.assertEqual(sample["after_first_wave"], count)
        self.assertEqual(sample["latency_us"]["p99.9"], 7_812.5)
        tail = sample["first_replies"]
        self.assertEqual(tail[AFTER_FIRST_REPLIES], 3_906.25)
        # Thirteen requests tie at the cutoff, including the first connection.
        self.assertEqual((tail["p999_with_setup"], tail["p999_requests"]), (2, 16))

    def test_late_connection_keeps_both_full_tails_but_withholds_partial_estimate(self):
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        cfg = dict(workers=[1], connections=[2], rounds=2)
        rows = []
        for i in range(2):
            data = batch(MIN_AFTER_FIRST_REPLIES, late=i == 1)
            row = metrics(*data, after_first_replies=True)
            row.update(dict.fromkeys(RSS, 1024))
            row.update(row.pop("first_replies"))
            rows.append(dict(row, id=[i, 2, 1, "qq"]))
        result, = summarize(manifest, cfg, rows, after_first_replies=True)
        self.assertEqual(result["p99.9"]["n"], 2)
        self.assertEqual((result["p999_with_setup"], result["p999_requests"]), (4, 32))
        self.assertEqual(result["after_first_replies_batches"], 1)
        self.assertEqual(result[AFTER_FIRST_REPLIES], {"n": 0})

    def test_decimal_cutoff_preserves_the_exact_start_and_saved_count(self):
        for count in (9_999, 10_000, 11_000):
            with self.subTest(count=count):
                data = decimal_cutoff_batch(count)
                sizes = ReplySizes(count + 1, 1, 1)
                sample = metrics(data, 1, count + 1, sizes, after_first_replies=True)
                details = sample.pop("first_replies")
                self.assertEqual(sample, metrics(data, 1, count + 1, sizes))
                self.assertEqual(sample["after_first_wave"], count)
                expected = 10.0 if count >= MIN_AFTER_FIRST_REPLIES else None
                self.assertEqual(details[AFTER_FIRST_REPLIES], expected)

    def test_first_replies_keep_unsorted_start_duration_and_setup_together(self):
        data, c, count, sizes = batch(MIN_AFTER_FIRST_REPLIES + 3)
        header, *lines = data.splitlines()
        reverse = b"\n".join([header, *reversed(lines)])
        details = metrics(data, c, count, sizes, after_first_replies=True)["first_replies"]
        self.assertEqual(metrics(reverse, c, count, sizes, after_first_replies=True)["first_replies"], details)


class ReportTest(unittest.TestCase):
    def test_round_pairs_can_reverse_both_comparisons_of_batch_medians(self):
        manifest = {"arms": {name: {"binary_sha256": name} for name in ("qq", "go")}}
        cfg = dict(workers=[1], connections=[2], rounds=12)
        sample = metrics(*batch(139))
        sample.update(dict.fromkeys(RSS, 1024))
        # Each pair shares a round. Store the two series in opposite orders.
        rows = []
        for name, series in (
            ("go", [(1, 300)] * 6 + [(0.5, 150)] * 6),
            ("qq", [(0.625, 180)] + [(1.25, 360)] * 5 + [(0.625, 180)] * 6),
        ):
            indices = range(12) if name == "qq" else reversed(range(12))
            for i in indices:
                span, tail = series[i]
                row = dict(sample, id=[i, 2, 1, name], span_s=span, requests=120_000, hits=[120_000],
                           latency_us=dict.fromkeys(sample["latency_us"], tail))
                rows.append(row)
        qq, go = summarize(manifest, cfg, rows, paired=True)
        self.assertEqual((qq["rps"]["median"], go["rps"]["median"]), (192_000, 180_000))
        self.assertEqual((qq["p99.9"]["median"], go["p99.9"]["median"]), (180, 225))
        self.assertNotIn("qq_over_reference", qq)
        ratios = go["qq_over_reference"]
        self.assertNotIn("established_window", ratios)
        for key, expected in (("rps", 0.8), ("p99.9", 1.2)):
            self.assertEqual([ratios[key][k] for k in ("n", "q1", "median", "q3")], [12] + [expected] * 3)
        for result in summarize(manifest, cfg, rows):
            self.assertNotIn("qq_over_reference", result)

        # In the same rounds the fixed interval has different rates and tails from the whole batch.
        cfg["window_ms"] = [140, 280]
        for row in rows:
            is_qq = row["id"][-1] == "qq"
            replies = int((15_750 if is_qq else 15_000) / row["span_s"])
            tail = row["latency_us"]["p99.9"] * (0.95 if is_qq else 1)
            row["established_window"] = dict(starts=replies + int(is_qq), completions=replies, p999_us=tail)
        qq, go = summarize(manifest, cfg, rows, paired=True)
        self.assertEqual([r["established_window"]["completions"]["median"] for r in (qq, go)], [25_200, 22_500])
        window = go["qq_over_reference"]["established_window"]
        self.assertEqual(window["p999_batches"], 12)
        for key, expected in (("rps", 0.84), ("p99.9", 1.14)):
            self.assertEqual([window[key][k] for k in ("n", "q1", "median", "q3")], [12] + [expected] * 3)

        # Each server misses the tail threshold once, in different rounds. Keep all throughput pairs.
        for row in (rows[0], rows[12]):
            row["established_window"].update(starts=9_999, completions=10_000, p999_us=None)
        _, go = summarize(manifest, cfg, rows, paired=True)
        window = go["qq_over_reference"]["established_window"]
        self.assertEqual((window["p999_batches"], window["p99.9"], window["rps"]["n"]), (10, {"n": 0}, 12))

    def test_varied_counts_weight_encoded_bytes_per_batch(self):
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        cfg = dict(workers=[1], connections=[2], rounds=2, profile="varied")
        sample = metrics(*batch(139))
        sample.update(dict.fromkeys(RSS, 1024))
        rows = []
        # One hit per pair, then 100 extra draws of the UTF-8 or nested body.
        for i, index in enumerate((2, 3)):
            hits = [1] * 54
            hits[index] += 100
            rows.append(dict(sample, id=[i, 2, 1, "qq"], hits=hits))
        result, = summarize(manifest, cfg, rows)
        sizes = result["request_body_bytes"]
        self.assertEqual((sizes["low"], sizes["high"]), (8_415, 11_115))
        counts = result["requests_by_body_bytes"]
        self.assertEqual({size: col["high"] for size, col in counts.items()},
                         {"38": 14, "43": 14, "55": 113, "82": 113})

    def test_request_mix_compares_bodies_within_each_round_and_configuration(self):
        manifest = {"arms": {name: {"binary_sha256": name} for name in ("qq", "c", "go")}}
        cfg = dict(workers=[1], connections=[2, 4], rounds=2, profile="varied")
        sample = metrics(*batch(139))
        sample.update(dict.fromkeys(RSS, 1024))
        rows = []
        # Equal byte counts and identical totals across rounds hide swaps between two 38-byte bodies.
        for connections in cfg["connections"]:
            for i in range(2):
                for name in manifest["arms"]:
                    hits = [1] * 54
                    shift = {"qq": 0, "c": 30, "go": -30}[name] if connections == 4 else 0
                    if i:
                        shift = -shift
                    hits[0] += 50 + shift
                    hits[4] += 50 - shift
                    rows.append(dict(sample, id=[i, connections, 1, name], hits=hits))
        results = list(summarize(manifest, cfg, rows, paired=True))
        self.assertEqual([row["max_unmatched_requests"] for row in results], [0, 0, 0, 30, 60, 60])
        pairs = [row["qq_over_reference"] for row in results if row["name"] != "qq"]
        self.assertEqual([pair["max_unmatched_requests"] for pair in pairs], [0, 0, 30, 30])

        # Matching qq in every round does not imply a match with the other reference.
        for row in rows:
            if row["id"][1] == 4 and row["id"][-1] == "c":
                row["hits"][0] = row["hits"][4] = 51
        _, c, go = list(summarize(manifest, cfg, rows, paired=True))[-3:]
        self.assertEqual(c["max_unmatched_requests"], 30)
        self.assertEqual(c["qq_over_reference"]["max_unmatched_requests"], 0)
        self.assertEqual(go["qq_over_reference"]["max_unmatched_requests"], 30)

    def render(self, sample, masks=("1", "2")):
        hardware = dict(server_cpus=[0], load_cpus=[1, 2], siblings=["0", *masks], governors=[None] * 3,
                        model="Test CPU", kernel="test")
        cfg = dict(hardware=hardware, rounds=1, requests=12_000, smoke=True, profile="hot",
                   oha={"version": "test"}, build="digest")
        arm = dict(label="qq", compile_ms=1, stripped_bytes=1, prod_o200k=1, test_o200k=0,
                   qq_pretty_prod_o200k=1, build=["qq", "build", "--release"], files={}, binary_sha256="0" * 64)
        manifest = dict(arms={"qq": arm}, tools={}, base_commit=None)
        return markdown(manifest, cfg, [sample], [], "control", "samples")

    def test_physical_load_cores_count_threads_by_membership(self):
        sample = dict(vmhwm_kib=2048, peak_kib=2048, end_kib=2048)
        self.assertIn("across 1 physical core.", self.render(sample, ("1-2", "1,2")))
        self.assertIn("across 2 physical cores.", self.render(sample))

    def test_missing_and_undercounted_peaks_disclaim_peak_ranking(self):
        sample = dict(vmhwm_kib=2048, peak_kib=2048, end_kib=2048)
        caveat = "These readings cannot support a peak RSS ranking."
        with self.subTest(case="consistent"):
            self.assertNotIn(caveat, self.render(sample))
        for field, value in (("vmhwm_kib", 1792), ("peak_kib", 1792), ("vmhwm_kib", None),
                             ("peak_kib", None), ("end_kib", None)):
            with self.subTest(field=field, value=value):
                row = dict(sample, **{field: value})
                self.assertIn(caveat, self.render(row))


if __name__ == "__main__":
    unittest.main()
