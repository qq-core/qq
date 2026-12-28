"""Reject impossible HTTP/1.1 traces even when their aggregate metrics match."""

from contextlib import nullcontext
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audit_spread
from check import totals, workload
from load import HEADER, sample
import run


def csv(rows, sizes):
    lines = [f"{t / 1000},0,{dial / 1000},{dial / 1000},{duration / 1000},{size},200".encode("ascii")
             for (t, dial, duration), size in zip(rows, sizes, strict=True)]
    return b"\n".join([HEADER, *lines]) + b"\n"


class LoadContractTest(unittest.TestCase):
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
                client.return_value = raw, {}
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
            for verify in (run.verify_controls, audit_spread.verify_controls):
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


if __name__ == "__main__":
    unittest.main()
