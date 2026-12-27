"""Verify both compact replay and the varied HTTP input semantics."""
from hashlib import sha256
import json
import unittest

from audit_spread import verify_payload, workload as expected_workload
from check import bodies, workload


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
