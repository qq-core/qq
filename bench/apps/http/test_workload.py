"""Verify both compact replay and the varied HTTP input semantics."""
from collections import Counter
from hashlib import sha256
import json
import threading
import unittest
from unittest.mock import Mock, patch

from audit_spread import verify_payload, workload as expected_workload
from check import bodies, check_concurrent, check_workloads, totals, usage, varied_usage, workload


class WorkloadTest(unittest.TestCase):
    def test_compact_payloads_replay_unchanged(self):
        for profile in ("hot", "spread"):
            for index in (0, 11, 27):
                with self.subTest(profile=profile, round=index):
                    tasks = expected_workload(index, profile)
                    verify_payload(bodies(workload(profile, index), profile), tasks, profile)

    def test_varied_inputs_preserve_counter_updates(self):
        for index in range(12):
            tasks = expected_workload(index, "spread")
            data = bodies(workload("varied", index), "varied")
            verify_payload(data, tasks, "varied")
            self.assertIn(b'"source":"caf\xc3\xa9"', data)
            self.assertIn(b'"meta":{"channel":"batch","verified":false}', data)
            self.assertNotEqual(sha256(data).digest(), sha256(bodies(tasks)).digest())

    def test_concurrent_control_checks_each_reply_even_if_response_length_is_unchanged(self):
        tasks = workload("varied", 0)
        selected = varied_usage(tasks[0], 2)
        expected = Counter({varied_usage(task, style): 2 for task in tasks for style in range(4)})
        for a, r, _ in tasks:
            expected.update((usage(a, 6, 23), usage(6, r, 89)))
        for corruption in (None, "account", "copy"):
            seen, local, area = Counter(), Counter(), Counter()
            lock = threading.Lock()

            def reply(_, body):
                row = json.loads(body)
                a, r, units = (row[key] for key in ("account", "region", "units"))
                with lock:
                    seen[body] += 1
                    local[a] += units
                    area[r] += units
                    good = totals(a, r, local[a], area[r])
                    if corruption and body == selected:
                        wrong = (totals(a + 1, r, local[a], area[r]) if corruption == "account"
                                 else totals(a, r, local[a], local[a]))
                        self.assertEqual(len(good), len(wrong))
                        return wrong
                    return good

            with patch("check.connection"), patch("check.send", side_effect=reply):
                if corruption:
                    reason = "unexpected response body" if corruption == "account" else "misrouted increments"
                    with self.assertRaisesRegex(ValueError, reason):
                        check_concurrent(0, sha256(), tasks, sentinels=(6, 6), varied=True)
                else:
                    check_concurrent(0, sha256(), tasks, sentinels=(6, 6), varied=True)
            self.assertEqual(seen, expected)

    def test_shared_keys_with_different_increments_check_intermediate_totals(self):
        tasks = [(7, 9, 13), (7, 2, 11), (3, 9, 17), (7, 9, 5)]

        def run(order, wrong=False):
            lock = threading.Lock()
            accounts, regions = Counter(), Counter()

            def reply(_, body):
                data = json.loads(body)
                a, r, n = data["account"], data["region"], data["units"]
                with lock:
                    accounts[a] += n
                    regions[r] += n
                    # Shift just the first reply for region 9. Its final value stays correct.
                    offset = int(wrong and r == 9 and regions[r] == n)
                    return totals(a, r, accounts[a], regions[r] + offset)

            digest = sha256()
            with patch("check.connection"), patch("check.send", side_effect=reply):
                check_concurrent(0, digest, order, sentinels=None)
            return digest.digest()

        self.assertEqual(run(tasks), run(tasks[::-1]))
        with self.assertRaisesRegex(ValueError, "misrouted increments"):
            run(tasks, wrong=True)

    def test_counter_updates_must_fit_their_request_intervals(self):
        def check(first, second):
            # Overlap all eight sends in each wave. Client 1 starts its second request
            # before client 2 receives its first reply, so their outer requests cannot overlap.
            wave = threading.Barrier(8, timeout=10)
            overlap = threading.Barrier(2, timeout=10)
            tail = [((n, n), (n + 8, n + 8)) for n in range(3, 9)]
            clients = [Mock(replies=iter(pairs)) for pairs in (first, second, *tail)]

            def reply(client, _):
                account, region = next(client.replies)
                if account == first[1][0]:
                    overlap.wait()
                wave.wait()
                if account == second[0][0]:
                    overlap.wait()
                return totals(7, 9, 23 + account * 3, 89 + region * 3)

            with (patch("check.probe"), patch("check.connection", side_effect=clients),
                  patch("check.send", side_effect=reply)):
                check_concurrent(0, sha256(), [(7, 9, 3)], sentinels=(9, 7), repeats=2)

        # Concurrent updates can take opposite orders on the two counters.
        check(((2, 1), (10, 10)), ((1, 2), (9, 9)))
        # Every rank appears once and both clients see increasing totals. Region
        # rank 9 has already returned when the request for rank 2 starts.
        with self.assertRaisesRegex(ValueError, "impossible counter order"):
            check(((2, 9), (10, 10)), ((1, 1), (9, 2)))
        # Each client also needs both updates before it can start its next request.
        with self.assertRaisesRegex(ValueError, "impossible counter order"):
            check(((1, 9), (2, 10)), ((9, 1), (10, 2)))

    def test_workload_control_catches_same_length_reply_from_a_later_round(self):
        cases = [(tasks, bodies(tasks, "varied")) for tasks in (workload("varied", 0), workload("varied", 1))]
        payloads = [body for _, payload in cases for body in payload.splitlines()]
        selected = cases[1][1].splitlines()[0]
        self.assertNotIn(selected, cases[0][1].splitlines())
        for corrupted in (False, True):
            sent, accounts, regions = [], Counter(), Counter()

            def reply(_, body):
                sent.append(body)
                row = json.loads(body)
                a, r, units = (row[key] for key in ("account", "region", "units"))
                accounts[a] += units
                regions[r] += units
                valid = totals(a, r, accounts[a], regions[r])
                if corrupted and body == selected:
                    wrong = totals(r, a, accounts[a], regions[r])
                    self.assertNotEqual(wrong, valid)
                    self.assertEqual(len(wrong), len(valid))
                    return wrong
                return valid

            with patch("check.connection"), patch("check.send", side_effect=reply):
                if corrupted:
                    with self.assertRaisesRegex(ValueError, "unexpected workload response"):
                        check_workloads(0, cases)
                    self.assertEqual(sent[-1], selected)
                else:
                    check_workloads(0, cases)
                    self.assertEqual(sent, payloads)

    def test_independent_replay_checks_wire_bytes(self):
        tasks = expected_workload(0, "spread")
        valid = bodies(tasks, "varied")
        compact_orders = ("aru", "ura", "aur", "rua")
        keys = dict(a="account", r="region", u="units")
        reordered = []
        for i, task in enumerate(tasks):
            values = dict(zip("aru", task, strict=True))
            reordered.append({keys[k]: values[k] for k in compact_orders[i % len(compact_orders)]})
        reordered_only = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in reordered)
        for invalid in (valid.replace(b'"units":100', b'"units":"100"', 1),
                        valid.replace(b'"account":10', b'"account":999,"account":10', 1),
                        reordered_only.encode("ascii")):
            with self.assertRaisesRegex(ValueError, "varied request bodies changed"):
                verify_payload(invalid, tasks, "varied")


if __name__ == "__main__":
    unittest.main()
