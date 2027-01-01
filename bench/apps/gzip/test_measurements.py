"""Check that gzip reports preserve the sample order and publish only complete data."""

from collections import Counter
from contextlib import redirect_stdout
import gzip
from hashlib import sha256
from io import BytesIO, StringIO
from itertools import permutations
import json
import os
from pathlib import Path
from struct import pack
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.gzip import measurements
from apps.gzip.measurements import compare, measurement_storage, run_job, summary_rows, write_report
from apps.gzip.report import replay
from apps.gzip.run import python_codec, python_jobs
from apps.gzip.test_report import recorded


class Measurements(unittest.TestCase):
    def test_dense_members_bound_read_ahead_and_preserve_the_last_payload(self):
        class Archive(BytesIO):
            largest = 0

            def read(self, size=-1):
                block = super().read(size)
                self.largest = max(self.largest, len(block))
                return block

        data = bytes(range(256)) * 129
        encoded = gzip.compress(b"", mtime=0) * 2048 + gzip.compress(data, compresslevel=0, mtime=0)
        archive = Archive(encoded)
        with patch.object(Path, "open", return_value=archive):
            result = measurements.verify(Path("archive.gz"), sha256(data).hexdigest(), len(data), concatenated=True)
        self.assertEqual(result, (sha256(encoded).hexdigest(), 2049))
        self.assertLessEqual(archive.largest, 32 * 1024)

    def test_elapsed_ratios_follow_rounds_across_rotating_positions(self):
        for operation in ("compress", "decompress"):
            report = recorded(operation)
            for i, row in enumerate(report["rounds"]):
                for sample in row:
                    shift = {"qq": 0, "gzip": 1, "zlib-ng-native": -1}[sample["program"]]
                    sample["wall_ns"] = 100 << ((i + shift) % 3)
            # Equal marginal times. In each round the reference can be on either side of qq.
            size = report["input"]["bytes"]
            summary = summary_rows(report, report["programs"], size)
            report["summary"] = summary
            self.assertEqual({row["median_wall_ns"] for row in summary.values()}, {200})
            expected = {"gzip": 0.5, "zlib-ng-native": 2.0}
            self.assertEqual(replay(report).get("median_qq_over_reference_time"), expected)
            with redirect_stdout(StringIO()) as out:
                measurements.print_summary(summary, size, operation == "decompress", report["rounds"])
            rows = [line.split() for line in out.getvalue().splitlines() if line.startswith("median ")]
            self.assertEqual([row[1] for row in rows].count("qq"), 1)
            ratios = {row[1]: float(field.split("=")[1]) for row in rows for field in row
                      if field.startswith("median_qq_over_reference_time=")}
            self.assertEqual(ratios, expected)

    def test_compression_cannot_time_the_same_path_on_two_mounts(self):
        mount = dict(mount_id=41, device="8:1", filesystem="ext4", vfs_options=["rw"])
        other = dict(mount, mount_id=42)
        storage = dict(input=mount, timed_input=other, output=mount)
        with (patch("apps.gzip.measurements.sys.platform", "linux"),
              patch("apps.gzip.measurements.mount_identity", side_effect=storage.values())):
            with self.assertRaisesRegex(ValueError, "inconsistent mounts"):
                measurement_storage(Path("plain"), Path("plain"), Path("out"))
        report = recorded("compress", schema=2)
        with self.assertRaisesRegex(ValueError, "inconsistent mounts"):
            replay(dict(report, storage=storage))
        decoded = recorded(schema=2)
        self.assertEqual(replay(dict(decoded, storage=storage)), replay(decoded))

    def test_generated_inputs_share_the_output_mount(self):
        mount = dict(mount_id=41, device="8:1", filesystem="ext4", vfs_options=["rw"])
        other = dict(mount, mount_id=42)
        report = recorded(schema=2)
        report["profile"] = "mixed"
        report["input"]["path"] = "/mixed.bin"
        report["storage"] = dict(input=other, timed_input=None, output=mount)
        with self.assertRaisesRegex(ValueError, "inconsistent mounts"):
            replay(report)
        report["storage"]["input"] = None
        report["storage"]["timed_input"] = other
        replay(report)
        report["level"] = 6
        archive = report["timed_input"]
        for job in report["programs"].values():
            argv = job["argv"]
            argv[argv.index(archive["path"])] = "/reference.gz"
        archive["path"] = "/reference.gz"
        with self.assertRaisesRegex(ValueError, "inconsistent mounts"):
            replay(report)

    def test_mount_options_match_even_if_the_first_observation_has_no_digest(self):
        mount = dict(mount_id=41, device="8:1", filesystem="ext4", vfs_options=["rw"])
        timed = dict(mount, super_options_sha256="a" * 64)
        storage = dict(input=mount, timed_input=timed, output=dict(timed, super_options_sha256="b" * 64))
        with self.assertRaisesRegex(ValueError, "invalid gzip mount"):
            replay(dict(recorded("compress", schema=2), storage=storage))

    def test_report_contains_verified_rounds_and_distinct_memory_samples(self):
        names = ("qq", "gzip", "zlib-ng", "flate2")
        plain = b"sample\n" * 40
        archive = gzip.compress(plain, mtime=0)
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            root = Path(folder)
            jobs = {name: ([name], root / name, False) for name in names}
            for _, path, _ in jobs.values():
                path.write_bytes(archive)
                path.chmod(0o600)
            attempts = Counter()

            def execute(name, job, child_env, *, observe, atomic_stdout, siblings):
                attempts[name] += 1
                if observe:
                    self.assertEqual(attempts[name], 1)
                    return len(archive), {}, 1024
                return len(archive), dict(wall_ns=attempts[name] * 100), None

            with patch("apps.gzip.measurements.run_job", side_effect=execute):
                results = compare(jobs, 12, {}, sha256(plain).hexdigest(), len(plain), False)
            results["summary"] = summary_rows(results, jobs, len(plain))
            report = root / "report.json"
            write_report(report, results)
            result = json.loads(report.read_bytes())
        self.assertEqual(len(result["rounds"]), 12)
        self.assertEqual(set(row["program"] for row in result["warmup"]), set(names))
        self.assertTrue(all(row["vmhwm_kib"] == 1024 and "wall_ns" not in row for row in result["warmup"]))
        order = [tuple(s["program"] for s in row) for row in result["rounds"]]
        stream = (result["warmup"][-1]["program"],) + sum(order, ())
        self.assertEqual(Counter(zip(stream, stream[1:])), Counter(dict.fromkeys(permutations(names, 2), 4)))
        for start in (0, 4, 8):
            for column in zip(*order[start:start + 4]):
                self.assertEqual(Counter(column), Counter(names))
        for row in (s for r in result["rounds"] for s in r):
            self.assertGreater(row["wall_ns"], 0)
            self.assertNotIn("vmhwm_kib", row)
            self.assertEqual(row["output_sha256"], sha256(archive).hexdigest())
        self.assertEqual(result["summary"]["qq"]["median_wall_ns"], 750)
        self.assertEqual(result["summary"]["qq"]["q1_wall_ns"], 475)
        self.assertEqual(result["summary"]["qq"]["q3_wall_ns"], 1025)

    @unittest.skipUnless(sys.platform == "linux" and Path("/proc/self/mountinfo").is_file(),
                         "requires Linux mount metadata")
    def test_storage_distinguishes_the_timed_archive_from_corpus_and_output(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            corpus = root / "corpus"
            corpus.touch()
            archive = Path("/proc/self/status")
            mounts = measurement_storage(corpus, archive, root)
            for name, path in (("input", corpus), ("timed_input", archive), ("output", root)):
                device = path.stat().st_dev
                self.assertEqual(mounts[name]["device"], f"{os.major(device)}:{os.minor(device)}")
            self.assertEqual(mounts["input"], mounts["output"])
            self.assertNotEqual(mounts["input"]["mount_id"], mounts["timed_input"]["mount_id"])
            self.assertEqual(mounts["timed_input"]["filesystem"], "proc")

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_comparison_matches_file_permissions_and_restores_umask(self):
        plain = b"one shared output\n"
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            root = Path(folder)
            direct, staged = root / "direct", root / "staged"
            writer = "from pathlib import Path; import sys; Path(sys.argv[1]).write_bytes(" + repr(plain) + ")"
            emit = "import sys; sys.stdout.buffer.write(" + repr(plain) + ")"
            jobs = {"qq": ([sys.executable, "-Bc", writer, direct], direct, False),
                    "gzip": ([sys.executable, "-Bc", emit], staged, True)}
            mask = os.umask(0o022)
            try:
                results = compare(jobs, 1, {}, sha256(plain).hexdigest(), len(plain), True, atomic_stdout=True)
                self.assertEqual([p.stat().st_mode & 0o777 for p in (direct, staged)], [0o600, 0o600])
                self.assertEqual(results["output_umask"], "0077")
                for sample in (*results["warmup"], *results["rounds"][0]):
                    self.assertEqual(sample["output_mode"], "0600")
                wrong = writer + "; Path(sys.argv[1]).chmod(0o644)"
                jobs["qq"] = ([sys.executable, "-Bc", wrong, direct], direct, False)
                with self.assertRaisesRegex(RuntimeError, "output mode"):
                    compare(jobs, 1, {}, sha256(plain).hexdigest(), len(plain), True, atomic_stdout=True)
                self.assertEqual(os.umask(0o022), 0o022)
            finally:
                os.umask(mask)

    @unittest.skipUnless(sys.platform == "linux", "Linux scheduling policy")
    def test_scheduling_is_checked_around_memory_and_timed_jobs(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            output = Path(directory) / "plain"
            output.write_bytes(b"plain")
            output.chmod(0o600)
            jobs = {"qq": (["qq"], output, False)}
            # A transient change can leave the initial and final settings identical.
            for edge in range(4):
                policies = [os.SCHED_OTHER] * 5
                policies[edge + 1] = os.SCHED_BATCH
                with (self.subTest(edge=edge), patch.object(os, "sched_getscheduler", side_effect=policies),
                      patch.object(measurements, "run_job", return_value=(5, dict(wall_ns=10), 1024)) as job):
                    with self.assertRaisesRegex(ValueError, "Driver scheduling"):
                        compare(jobs, 1, {}, sha256(b"plain").hexdigest(), 5, True)
                    self.assertEqual([call.kwargs["observe"] for call in job.call_args_list],
                                     [True, False][:(edge + 1) // 2])

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_quiet_window_keeps_only_samples_verified_before_yielding(self):
        plain = b"a verified sample\n"
        archive = gzip.compress(plain, mtime=0)
        for after in (0, 3, 4):
            with self.subTest(after=after), TemporaryDirectory() as folder, redirect_stdout(StringIO()):
                root = Path(folder)
                pause = root / "hold"
                jobs = {name: ([name], root / name, False) for name in ("qq", "gzip")}
                attempts = []
                if after == 0:
                    pause.touch()

                def execute(name, job, child_env, *, observe, atomic_stdout, siblings):
                    attempts.append(name)
                    job[1].write_bytes(archive)
                    if len(attempts) == after:
                        pause.touch()
                    return len(archive), {} if observe else dict(wall_ns=100), 1024 if observe else None

                mask = os.umask(0o022)
                try:
                    with (patch.object(measurements, "run_job", side_effect=execute),
                          patch.object(measurements, "verify", wraps=measurements.verify) as verify):
                        with self.assertRaises(measurements.MeasurementPaused):
                            compare(jobs, 1, {}, sha256(plain).hexdigest(), len(plain), False, pause_file=pause)
                    self.assertEqual(verify.call_count, after)
                    self.assertEqual(len(attempts), after)
                    outputs = {name: job[1].read_bytes() for name, job in jobs.items() if job[1].exists()}
                    self.assertEqual(outputs, dict.fromkeys(attempts, archive))
                    self.assertEqual(os.umask(0o022), 0o022)
                finally:
                    os.umask(mask)

    def test_bad_archive_fails_before_returning_a_sample(self):
        plain = b"complete\n"
        archive = gzip.compress(plain, mtime=0) + b"trailing"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "archive.gz"
            path.write_bytes(archive)
            with patch("apps.gzip.measurements.run_job", return_value=(len(archive), {}, 1024)):
                with self.assertRaisesRegex(RuntimeError, "trailing gzip data"):
                    compare({"qq": (["qq"], path, False)}, 1, {}, sha256(plain).hexdigest(), len(plain), False)

    def test_python_decoder_checks_all_members_across_reads(self):
        first = gzip.compress(b"first", mtime=0)
        # End the first member one byte before the decoder's read boundary.
        extra = bytes(65_534 - len(first) - 6)
        field = pack("<2sH", b"QQ", len(extra)) + extra
        first = first[:3] + b"\x04" + first[4:10] + pack("<H", len(field)) + field + first[10:]
        empty = gzip.compress(b"", mtime=0)
        members = first + empty + gzip.compress(b"second", mtime=0) + empty
        with TemporaryDirectory() as folder:
            archive, output = (Path(folder) / name for name in ("members.gz", "output"))
            command = [sys.executable, "-B", "-c", python_codec("zlib", 6, True), archive, output]
            archive.write_bytes(members)
            done = subprocess.run(command, capture_output=True, timeout=10)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(output.read_bytes(), b"firstsecond")
            archive.write_bytes(members[:-1])
            done = subprocess.run(command, capture_output=True, timeout=10)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn(b"incomplete gzip data", done.stderr)

    def test_python_decoder_bounds_writes_and_resumes_within_a_member(self):
        line = b"GET /items HTTP/1.1\n"
        logs = line * 150_000
        members = b"".join(gzip.compress(part, mtime=0) for part in (logs, b"", b"last"))
        writes = []

        class Output(BytesIO):
            def write(self, data):
                writes.append(data)
                return len(data)

        def stream(path, mode):
            return BytesIO(members) if mode == "rb" else Output()

        with patch.object(sys, "argv", ["-c", "input", "output"]):
            exec(python_codec("zlib", 6, True), {"open": stream})
        self.assertEqual(b"".join(writes), logs + b"last")
        self.assertLessEqual(max(map(len, writes)), 1 << 20)

    def test_inline_codec_publishes_after_the_child_exits(self):
        opts = SimpleNamespace(zlib_ng=False, cramjam=False, level=6, decode=True)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.gz"
            source.write_bytes(gzip.compress(b"payload", mtime=0))
            jobs = {}
            python_jobs(opts, source, root, jobs, {}, None)
            name = "python-zlib"
            job = jobs[name]
            output = job[1]
            for rc in (1, 0):
                with self.subTest(returncode=rc):
                    observed = []

                    def child(argv, **kwargs):
                        stage = Path(argv[-1])
                        stage.write_bytes(b"payload")
                        observed.append((output.exists(), stage.parent))
                        return subprocess.CompletedProcess(argv, rc, stderr=b"")

                    with patch("apps.gzip.measurements.subprocess.run", side_effect=child):
                        if rc:
                            with self.assertRaisesRegex(RuntimeError, "python-zlib failed"):
                                run_job(name, job, None)
                        else:
                            size, timing, peak = run_job(name, job, None)
                            self.assertEqual(size, 7)
                            self.assertGreater(timing["wall_ns"], 0)
                            self.assertIsNone(peak)
                    self.assertEqual(observed, [(False, root)])
                    self.assertEqual(set(root.iterdir()), {source} if rc else {source, output})
                    if not rc:
                        self.assertEqual(output.read_bytes(), b"payload")

    def test_rejects_links_to_an_already_decoded_file(self):
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            root = Path(folder)
            source = root / "previous"
            source.write_bytes(b"payload")
            source.chmod(0o600)
            output = root / "decoded"
            for link in ("link", "symlink"):
                with self.subTest(link=link):
                    code = f"import os, sys\nos.{link}(*sys.argv[1:])"
                    job = ([sys.executable, "-c", code, source, output], output, False)
                    with self.assertRaisesRegex(RuntimeError, "regular file"):
                        compare({"decoder": job}, 1, None, sha256(b"payload").hexdigest(), 7, True)
                    self.assertEqual(source.read_bytes(), b"payload")

    def test_report_publication_preserves_existing_report_and_cleans_sibling(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            previous = root / "previous.json"
            previous.write_bytes(b"previous")
            report = root / "report.json"
            report.symlink_to(previous)
            with self.assertRaises(FileExistsError):
                write_report(report, {"new": "report"})
            self.assertTrue(report.is_symlink())
            self.assertEqual(previous.read_bytes(), b"previous")
            self.assertEqual(sorted(path.name for path in root.iterdir()), ["previous.json", "report.json"])


if __name__ == "__main__":
    unittest.main()
