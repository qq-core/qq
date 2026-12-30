"""Keep the load client's actual CSV when later batch checks fail."""

from contextlib import contextmanager, nullcontext
import gzip
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import unittest
from unittest.mock import patch

from check import ReplySizes
import load


class CaptureFailureTest(unittest.TestCase):
    def test_failed_client_preserves_partial_output(self):
        csv = load.HEADER + b"\n0,0,0.01,0.02,0.03,8,200\n0.1,0,"
        for error in (subprocess.CalledProcessError(1, "oha", output=csv),
                      subprocess.TimeoutExpired("oha", 120, output=csv),
                      subprocess.TimeoutExpired("oha", 120)):
            with self.subTest(error=error), TemporaryDirectory() as temp:
                raw = Path(temp) / "batch.csv.pending"
                with (patch.object(load, "server", return_value=nullcontext(8080)), patch.object(load, "probe"),
                      patch.object(load, "run_client", side_effect=error),
                      self.assertRaises(type(error)) as caught):
                    load.sample("measure", "qq", [12], "oha", [14], 1, ((), ()), None, 1, 4, raw)
                self.assertIs(caught.exception, error)
                if error.output:
                    self.assertEqual(gzip.decompress(raw.read_bytes()), csv)
                else:
                    self.assertFalse(raw.exists())

    def test_returned_csv_survives_post_load_errors(self):
        csv = load.HEADER + (b"\n0,0,0.01,0.02,0.03,8,200\n0.1,0,0,0.001,0.005,8,200\n"
                             b"0.3,0,0,0.001,0.005,8,200\n0.4,0,0,0.001,0.005,8,200\n")
        for phase in ("startup", "counters", "shutdown", "metrics", "write", None):
            with self.subTest(phase=phase), TemporaryDirectory() as temp:
                root = Path(temp)
                raw = (root / "missing" if phase == "write" else root) / "batch.csv.gz.pending"
                injected = ValueError(phase)

                @contextmanager
                def server(*_):
                    try:
                        yield 8080
                    finally:
                        self.assertFalse(raw.exists(), "raw capture must follow server teardown")
                        if phase == "shutdown":
                            raise injected

                initial = injected if phase == "startup" else []
                final = injected if phase in ("counters", "write") else [2, 2]
                usage = dict(wall_ns=500_000_000, user_us=100_000, system_us=1_000)
                with (patch.object(load, "server", server),
                      patch.object(load, "probe", side_effect=[initial, final]),
                      patch.object(load, "run_client", return_value=(csv, usage)) as client,
                      patch.object(load, "response_sizes", return_value=ReplySizes(32, 8, 8)),
                      patch.object(load, "metrics", wraps=load.metrics,
                                   side_effect=injected if phase == "metrics" else None)):
                    args = ("measure", "qq", [12], "oha", [14], 1, ((), ()), root / "inputs", 1, 4, raw)
                    if phase is None:
                        row = load.sample(*args, window_ms=[100, 200])
                        self.assertEqual(row["established_window"]["starts"], 1)
                        self.assertEqual(row["raw_sha256"], sha256(raw.read_bytes()).hexdigest())
                    else:
                        with self.assertRaises(ValueError) as caught:
                            load.sample(*args, window_ms=[100, 200])
                        self.assertIs(caught.exception, injected)
                self.assertEqual(client.call_count, 0 if phase == "startup" else 1)
                if phase in ("startup", "write"):
                    self.assertFalse(raw.exists())
                    if phase == "write":
                        self.assertIn(str(raw), injected.__notes__[0])
                else:
                    self.assertEqual(gzip.decompress(raw.read_bytes()), csv)


if __name__ == "__main__":
    unittest.main()
