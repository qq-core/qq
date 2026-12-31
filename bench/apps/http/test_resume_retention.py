"""Check that ordinary resume preserves CSVs outside the accepted sample journal."""

import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from check import response_sizes, totals
from load import HEADER

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.http import run


def accepted_sample(cpus, load_cpus, tasks, connections, requests, pending, duration):
    hits = [requests]
    account, region, step = tasks[0]
    rows = [HEADER]
    for i in range(requests):
        size = len(totals(account, region, 23 + (i + 1) * step, 89 + (i + 1) * step))
        dial = "0.00005" if i < connections else "0"
        rows.append(f"{i / 1000},0,{dial},0.0001,{duration},{size},200".encode("ascii"))
    csv = b"\n".join(rows) + b"\n"
    data = gzip.compress(csv, mtime=0)
    pending.write_bytes(data)
    return dict(**run.metrics(csv, connections, requests, response_sizes(tasks, hits, requests)), hits=hits,
                server_cpus=cpus, load_cpus=load_cpus, raw_sha256=sha256(data).hexdigest(),
                client_usage=dict(wall_ns=12_100_000_000, user_us=10_000, system_us=1000),
                vmhwm_kib=None, end_kib=None, peak_kib=None)


class ResumeRetentionTest(unittest.TestCase):
    def test_duplicate_fields_in_saved_metadata_and_samples_are_rejected(self):
        with TemporaryDirectory() as temp:
            out = Path(temp)
            cfg = dict(rounds=1, requests=12_000, smoke=True, connections=[64], workers=[1],
                       hardware=dict(server_cpus=[0], load_cpus=[1]))
            settings, journal = out / "settings.json", out / "samples.ndjson"
            settings.write_text(json.dumps(cfg).replace('"rounds": 1', '"rounds": 12, "rounds": 1', 1))
            journal.write_text('{"vmhwm_kib": 4096, "vmhwm_kib": 2048}\n')
            with self.subTest(reader="settings"), self.assertRaisesRegex(ValueError, "duplicate JSON field"):
                run.read_settings(out)
            with self.subTest(reader="sample journal"), self.assertRaisesRegex(ValueError, "duplicate JSON field"):
                run.recorded(out)

    def test_unrecorded_captures_survive_retries_and_are_excluded_from_the_seal(self):
        with TemporaryDirectory() as temp:
            work = Path(temp).resolve()
            build, out, oha = (work / name for name in ("build", "out", "oha"))
            build.mkdir()
            oha.write_bytes(b"load client")
            manifest = dict(arms={name: dict(binary_sha256=sha256(name.encode()).hexdigest())
                                  for name in ("qq", "hyper")}, launcher_sha256="b" * 64)
            (build / "build.json").write_text(json.dumps(manifest))
            tool = dict(sha256=sha256(oha.read_bytes()).hexdigest())
            hardware = dict(server_cpus=[0], load_cpus=[1], siblings=["0", "1"])
            argv = ["run.py", str(build), str(out), "--server-cpus", "0", "--load-cpus", "1",
                    "--connections", "64", "--profile", "hot", "--smoke", "--oha", str(oha)]
            rejected = [gzip.compress(HEADER + suffix, mtime=0)
                        for suffix in (b"\nfirst rejection", b"\nsecond rejection")]
            orphan = gzip.compress(HEADER + b"\ninterrupted before journal append", mtime=0)
            leftovers = gzip.compress(HEADER + b"\ninterrupted before publication", mtime=0)
            failures = iter(rejected)
            durations = iter((0.0005, 0.0005, 0.0006, 0.0006))
            calls = []

            def capture(_, exe, cpus, _client, load_cpus, _load_workers, tasks, _inputs, c, n, pending):
                calls.append(exe.name)
                if len(calls) in (2, 3):
                    pending.write_bytes(next(failures))
                    raise ValueError("sample validation failed")
                return accepted_sample(cpus, load_cpus, tasks, c, n, pending, next(durations))

            with (patch.dict(run.os.environ, {"QQ_BIN": ""}), patch.object(run, "verify"),
                  patch.object(run, "hardware", return_value=hardware), patch.object(run, "tool", return_value=tool),
                  patch.object(run, "capture_runtime", return_value={}), patch.object(run, "check_batch_runtime"),
                  patch.object(run, "validate", return_value="a" * 64), patch.object(run, "sample", capture),
                  patch.object(sys, "argv", argv)):
                with self.assertRaisesRegex(ValueError, "sample validation failed"):
                    run.main()
                first = run.raw_file(out, 0).read_bytes()
                journal = out / "samples.ndjson"
                prefix = journal.read_bytes()
                self.assertEqual(len(prefix.splitlines()), 1)
                self.assertFalse((out / "complete.json").exists())

                raw = run.raw_file(out, 1)
                raw.write_bytes(orphan)
                raw.with_suffix(".pending").write_bytes(leftovers)
                argv.append("--resume")
                with self.assertRaisesRegex(ValueError, "sample validation failed"):
                    run.main()
                self.assertEqual(journal.read_bytes(), prefix)
                self.assertFalse((out / "complete.json").exists())

                with self.assertRaisesRegex(ValueError, "repeated HTTP CSV"):
                    run.main()
                self.assertEqual(journal.read_bytes(), prefix)
                self.assertFalse(raw.exists())

                original_open = Path.open

                def short_append(path, mode="r", *args, **kwargs):
                    stream = original_open(path, mode, *args, **kwargs)
                    if path == journal and "a" in mode:
                        write = stream.write
                        stream.write = lambda data: write(data[:17])
                    return stream

                with patch.object(Path, "open", short_append), self.assertRaisesRegex(OSError, "short write"):
                    run.main()
                self.assertEqual(journal.read_bytes(), prefix)
                self.assertFalse((out / "complete.json").exists())
                interrupted = raw.read_bytes()
                run.main()

            first_arm, second_arm = [job[3] for job in run.schedule(list(manifest["arms"]), [64], [1], 1)]
            self.assertEqual(calls, [first_arm] + [second_arm] * 5)
            self.assertEqual(run.raw_file(out, 0).read_bytes(), first)
            self.assertTrue(journal.read_bytes().startswith(prefix))
            self.assertEqual(len(journal.read_bytes().splitlines()), 2)
            self.assertEqual(set(out.glob("*.csv.gz")), {run.raw_file(out, 0), raw})
            self.assertEqual(run.read(out / "complete.json"), run.seal(out, 2))
            captures = sorted(path.read_bytes() for path in (out / "unrecorded").rglob("*") if path.is_file())
            self.assertEqual(captures, sorted([*rejected, orphan, leftovers, first, interrupted]))


if __name__ == "__main__":
    unittest.main()
