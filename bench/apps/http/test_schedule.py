"""Check the full HTTP grid without running any servers."""
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
from io import StringIO
from itertools import pairwise, permutations, product
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import audit_spread
from apps.http import run
from apps import flagship
from check import response_sizes


class ScheduleTest(unittest.TestCase):
    def test_reference_build_cannot_start_a_run_that_report_will_reject(self):
        with tempfile.TemporaryDirectory() as temp:
            build = Path(temp)
            run.save(build / "build.json", {"arms": {"hyper": {}}})
            args = ["run.py", temp, str(build / "out"), "--server-cpus", "0", "--load-cpus", "1", "--connections", "64"]
            for compiler, mode in product(("", "selected-qq"), ([], ["--smoke"])):
                with (self.subTest(compiler=compiler, mode=mode), patch.object(sys, "argv", args + mode),
                      patch.dict(os.environ, QQ_BIN=compiler), patch.object(run, "verify"),
                      patch.object(run, "workload", side_effect=AssertionError("scheduled a reference-only run"))):
                    with self.assertRaisesRegex(ValueError, "requires a qq server in the build"):
                        run.main()

    def test_resume_and_sample_publication_require_matching_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp).resolve()
            build, out, pause = work / "build", work / "out", work / "pause"
            build.mkdir()
            (build / "qq").write_bytes(b"server")
            (build / "measure").write_bytes(b"launcher")
            oha = work / "oha"
            oha.write_bytes(b"client")
            arms = {"qq": {"binary_sha256": sha256(b"server").hexdigest()}}
            launcher = sha256(b"launcher").hexdigest()
            tool = {"sha256": sha256(b"client").hexdigest()}
            (build / "build.json").write_text(json.dumps({"arms": arms, "launcher_sha256": launcher}))
            pause.touch()
            argv = ["run.py", str(build), str(out), "--server-cpus", "0", "--load-cpus", "1",
                    "--connections", "64", "--smoke", "--pause-file", str(pause), "--oha", str(oha)]
            hardware = dict(server_cpus=[0], load_cpus=[1], siblings=["0", "1"], governors=["performance"] * 2)
            with (patch.dict(os.environ, {"QQ_BIN": "", "LD_BIND_NOW": ""}), patch.object(run, "verify"),
                  patch.object(run, "hardware", return_value=hardware) as host,
                  patch.object(run, "tool", return_value=tool),
                  patch("apps.runtime.linked_libraries", return_value=[]) as linked,
                  patch.object(sys, "argv", argv)):
                with self.assertRaises(SystemExit) as stopped:
                    run.main()
                self.assertEqual(stopped.exception.code, 75)
                self.assertEqual([call.args[0] for call in linked.call_args_list],
                                 [build / "qq", build / "measure", oha])
                saved = (out / "settings.json").read_bytes()
                argv.append("--resume")
                pause.unlink()
                pause.symlink_to(work / "missing")
                with self.assertRaises(SystemExit) as stopped:
                    run.main()
                self.assertEqual(stopped.exception.code, 75)
                for key in ("LD_BIND_NOW", "RUST_MIN_STACK"):
                    with patch.dict(os.environ, {key: "33554432"}):
                        with self.assertRaisesRegex(ValueError, "runtime libraries or launch settings changed"):
                            run.main()
                self.assertEqual((out / "settings.json").read_bytes(), saved)
                self.assertFalse((out / "samples.ndjson").exists())
                pause.unlink()

                def change_library():
                    linked.return_value = [dict(name="libc.so", path="/new/libc.so", sha256="a" * 64, bytes=20)]

                def change_client():
                    oha.write_bytes(b"replacement")

                def change_governor():
                    host.return_value = dict(hardware, governors=["performance", "powersave"])

                for change, error in ((change_library, "runtime libraries or launch settings changed"),
                                      (change_governor, "hardware changed for governors"),
                                      (change_client, "benchmark executable changed")):
                    with self.subTest(change=change.__name__):
                        def interrupted_sample(*args):
                            args[-1].write_bytes(b"recorded CSV")
                            change()
                            return {}

                        with (patch.object(run, "validate", return_value="a" * 64),
                              patch.object(run, "sample", side_effect=interrupted_sample) as sample):
                            with self.assertRaisesRegex(ValueError, error):
                                run.main()
                            sample.assert_called_once()
                        self.assertEqual((out / "samples.ndjson").read_bytes(), b"")
                        self.assertEqual(list(out.glob("0000.*")), [])
                        linked.return_value = []
                        host.return_value = hardware

    def test_only_pinned_driver_rejects_extra_cpus_even_without_siblings(self):
        hw = dict(server_cpus=[0], load_cpus=[1], siblings=["0", "1"])
        with (patch.object(os, "sched_getaffinity", return_value={0, 1, 2}, create=True),
              patch.object(run, "hardware", return_value=hw)):
            run.check_batch_hardware(hw)
            with self.assertRaisesRegex(ValueError, "driver affinity"):
                run.check_batch_hardware(hw, pinned=True)

    def test_resume_checks_retained_csv(self):
        tasks = run.workload("hot", 0)
        body = run.bodies(tasks, "hot")
        input_hash = sha256(body).hexdigest()
        binary_hash = "a" * 64
        second_body = run.bodies(run.workload("hot", 1), "hot")
        cfg = dict(profile="hot", inputs=[input_hash, sha256(second_body).hexdigest()], requests=2,
                   hardware=dict(server_cpus=[0], load_cpus=[1]))
        manifest = dict(arms={"qq": dict(binary_sha256=binary_hash)})
        job = (0, 1, 1, "qq")
        jobs = [job, (1, 1, 1, "qq")]
        expected = response_sizes(tasks, [2], 2)
        raw = (b"request-start,DNS,DNS+dialup,Response-delay,request-duration,bytes,status\n"
               b"0,0,0.1,0.2,0.5,%d,200\n0.5,0,0,0.2,0.75,%d,200\n") % (expected.minimum, expected.maximum)
        data = gzip.compress(raw, mtime=0)
        row = run.metrics(raw, 1, 2, expected)
        row.update(id=list(job), hits=[2], raw_sha256=sha256(data).hexdigest(), binary_sha256=binary_hash,
                   input_sha256=input_hash, started="2026-01-01T00:00:00+00:00", server_cpus=[0], load_cpus=[1],
                   vmhwm_kib=None, peak_kib=None, end_kib=None)
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            run.inputs(out, 0).write_bytes(body)
            run.inputs(out, 1).write_bytes(second_body)
            run.raw_file(out, 0).write_bytes(data)
            log = out / "samples.ndjson"
            saved = {k: v for k, v in row.items() if k not in ("trace_sha256", "relative_trace_sha256")}
            log.write_text(json.dumps(saved) + "\n")
            self.assertEqual(run.verify_rows(out, cfg, manifest, jobs, full=False), [row])
            invalid = dict(cfg, hardware=dict(cfg["hardware"], pagesize=0))
            with self.assertRaisesRegex(ValueError, "RSS page size"):
                run.verify_rows(out, invalid, manifest, jobs, full=False)
            for page, kib in ((4096, 1), (16384, 4), (65536, 16)):
                hardware = dict(cfg["hardware"], pagesize=page)
                for field in run.RSS:
                    log.write_text(json.dumps(dict(saved, **{field: kib})) + "\n")
                    with self.subTest(page=page, field=field), self.assertRaisesRegex(ValueError, field):
                        run.verify_rows(out, dict(cfg, hardware=hardware), manifest, jobs, full=False)
            log.write_text(json.dumps(saved) + "\n")
            other = (0, 1, 1, "hyper")
            manifest["arms"]["hyper"] = dict(binary_sha256="b" * 64)

            def second_batch(trace):
                packed = gzip.compress(trace, mtime=1)
                self.assertNotEqual(data, packed)
                run.raw_file(out, 1).write_bytes(packed)
                copy = dict(row, id=list(other), binary_sha256="b" * 64, raw_sha256=sha256(packed).hexdigest(),
                            started="2026-01-01T00:00:01+00:00")
                copy.update(run.metrics(trace, 1, 2, expected))
                log.write_text(json.dumps(row) + "\n" + json.dumps(copy) + "\n")
                return copy

            header, first, second = raw.splitlines(keepends=True)
            shifted = raw.replace(b"\n0", b"\n1")
            for trace in (raw, shifted, raw.replace(b"\n", b"\r\n"), header + second + first,
                          raw.replace(b"0.2", b"2e-1"), raw.replace(b",0,", b",-0,")):
                second_batch(trace)
                for full in (False, True):
                    schedule = [job, other] if full else [job, other, jobs[1]]
                    with self.subTest(trace=trace, full=full), self.assertRaisesRegex(ValueError, "repeated HTTP CSV"):
                        run.verify_rows(out, cfg, manifest, schedule, full=full)
            # Distinct response delays can yield identical aggregate latency and throughput.
            copy = second_batch(raw.replace(b"0.2", b"0.21", 1))
            # A temporary log can supply a different memory reading while every CSV still agrees.
            sealed = run.digest(log)
            self.assertEqual(run.verify_rows(out, cfg, manifest, [job, other], full=True, sample_hash=sealed),
                             [row, copy])
            log.write_text(json.dumps(dict(row, vmhwm_kib=4096)) + "\n" + json.dumps(copy) + "\n")
            with self.assertRaisesRegex(ValueError, "sample log changed"):
                run.verify_rows(out, cfg, manifest, [job, other], full=True, sample_hash=sealed)
            row["rps"] *= 2
            log.write_text(json.dumps(row) + "\n")
            with self.assertRaisesRegex(ValueError, "rps"):
                run.verify_rows(out, cfg, manifest, jobs, full=False)

    def test_dispatcher_requires_a_reference_and_records_sibling_counters(self):
        http_args = ["--server-cpus", "0", "--load-cpus", "1", "--connections", "64"]
        manifest = {"arms": {"qq": {}}, "tools": {"qq": {"sha256": "pinned", "std": {}}}}
        counts = dict.fromkeys(("root_unsafe_blocks", "root_uses_mem", "root_extern", "reachable_trust_count"), 0)

        def call_runner(command, env):
            self.assertEqual(command[2], flagship.HERE / "http/run.py")
            with (patch.object(sys, "argv", list(map(str, command[2:]))),
                  patch.dict(os.environ, {"QQ_BIN": env["QQ_BIN"]})):
                return run.main()

        hardware = dict(server_cpus=[0], load_cpus=[1], siblings=["0,2", "1,3"])
        with (tempfile.TemporaryDirectory() as tmp, patch.object(flagship, "check_qq", return_value=counts),
              patch.object(flagship.subprocess, "call", side_effect=call_runner), patch.object(run, "verify"),
              patch.object(run, "check_compiler"), patch.object(run, "fingerprints", return_value={}),
              patch.object(run, "capture_runtime", return_value={}), patch.object(run, "tool", return_value={}),
              patch.object(run, "hardware", return_value=hardware),
              patch.object(os, "sched_setaffinity", create=True) as pin,
              patch.object(run, "verify_rows", side_effect=RuntimeError("before controls"))):
            build, out = Path(tmp), Path(tmp) / "out"
            args = ["flagship.py", "--qq", "selected-qq", "http", "--compare", str(build), str(out), *http_args]
            run.save(build / "build.json", manifest)
            with patch.object(sys, "argv", args), self.assertRaisesRegex(ValueError, "at least one reference server"):
                flagship.main()
            manifest["arms"]["hyper"] = {}
            run.save(build / "build.json", manifest)
            with patch.object(sys, "argv", args), self.assertRaisesRegex(RuntimeError, "before controls"):
                flagship.main()
            cfg = run.read_settings(out)
            self.assertIn(run.sibling_activity.CLOCK_TICKS, cfg)
            pin.assert_called_once_with(0, {0, 1})
            args.append("--resume")
            with patch.object(sys, "argv", args), self.assertRaisesRegex(RuntimeError, "before controls"):
                flagship.main()
            self.assertEqual(pin.call_count, 2)
            # Resume an older pilot without changing its recorded settings.
            del cfg[run.sibling_activity.CLOCK_TICKS]
            run.save(out / "settings.json", cfg)
            pin.reset_mock()
            with patch.object(sys, "argv", args), self.assertRaisesRegex(RuntimeError, "before controls"):
                flagship.main()
            pin.assert_not_called()

    def test_comparison_retains_verified_batches_when_isolation_fails(self):
        # Each sample stays within 5%. A 2% aggregate must retain any missing memory observations.
        self.check_failed_comparison(2, [0, 9, 19])
        self.check_failed_comparison(2, [])
        self.check_failed_comparison(0, [9])

    def test_comparison_does_not_seal_changed_batch_files(self):
        for path in (run.raw_file, run.inputs):
            with self.subTest(file=path.__name__):
                self.check_failed_comparison(0, [], replace=path)

    def check_failed_comparison(self, busy, missing, *, replace=None):
        def replay(out, cfg, manifest, jobs, *, full, pause, sample_hash=None):
            if full:
                self.assertEqual(sample_hash, run.digest(out / "samples.ndjson"))
            rows = []
            for i, job in enumerate(jobs):
                ns = i * 2_000_000_000
                times = [ns + t for t in (1, 2, 3, 1_200_000_003, 1_200_000_004, 1_200_000_005)]
                counters = {"2": [i * busy, ns, (i + 1) * busy, ns + busy * 10_000_000]}
                raw = run.raw_file(out, i)
                if not full:
                    raw.write_bytes(str(i).encode())
                rows.append(dict(id=job, raw_sha256=run.digest(raw), relative_trace_sha256=str(i),
                                 server_cpus=[0], load_cpus=[1], span_s=1,
                                 client_usage=dict(wall_ns=1_100_000_000), vmhwm_kib=None if i in missing else 512,
                                 sibling_counters=dict(window_ns=times, counters=counters)))
            if not full:
                (out / "samples.ndjson").write_text("".join(json.dumps(row) + "\n" for row in rows))
                run.save(out / "controls.json", {name + "-1": "a" * 64 for name in manifest["arms"]})
            elif replace:
                replace(out, 0).write_bytes(replace(out, 1).read_bytes())
            return rows

        with tempfile.TemporaryDirectory() as tmp:
            build, out = Path(tmp), Path(tmp) / "samples"
            arms = {name: {"binary_sha256": name} for name in ("qq", "c")}
            run.save(build / "build.json", dict(arms=arms, launcher_sha256="launcher"))
            client = build / "oha"
            client.touch()
            hw = dict(server_cpus=[0], load_cpus=[1], siblings=["0,2", "1"])
            args = ["run.py", str(build), str(out), "--comparison", "--oha", str(client),
                    "--server-cpus", "0", "--load-cpus", "1", "--connections", "64"]
            with (patch.object(sys, "argv", args), patch.dict(os.environ, QQ_BIN=""), patch.object(run, "verify"),
                  patch.object(run, "capture_runtime", return_value={}), patch.object(run, "hardware", return_value=hw),
                  patch.object(run, "tool", return_value={"sha256": run.digest(client)}),
                  patch.object(os, "sched_setaffinity", create=True), patch.object(os, "sysconf", return_value=100),
                  patch.object(run, "verify_rows", side_effect=replay),
                  patch.object(run, "validate", return_value="a" * 64),
                  patch.object(sys, "stderr", new_callable=StringIO) as error):
                if replace:
                    with self.assertRaisesRegex(ValueError, "batch files changed"):
                        run.main()
                    self.assertFalse((out / "complete.json").exists())
                    return
                if busy:
                    with self.assertRaises(SystemExit) as stopped:
                        run.main()
                    self.assertEqual(stopped.exception.code, 2)
                    reason = json.loads(error.getvalue().split("limit. ")[1])
                    self.assertEqual(reason["samples_over_limit"], [])
                    self.assertEqual(reason["groups_over_limit"]["all"], [2])
                    if missing:
                        self.assertEqual(reason["missing_vmhwm_batches"], missing)
                    else:
                        self.assertNotIn("missing_vmhwm_batches", reason)
                else:
                    with self.assertRaisesRegex(ValueError, "Missing server VmHWM in 1 of 20"):
                        run.main()
            self.assertEqual(run.read(out / "complete.json"), run.seal(out, 20))
            self.assertEqual(len(run.recorded(out)), 20)

    def test_default_balances_positions_and_predecessors_per_configuration(self):
        connections, workers = audit_spread.CONNECTIONS, [1, 2]
        for size in range(1, len(audit_spread.ARMS) + 1):
            with self.subTest(servers=size):
                names = audit_spread.ARMS[:size]
                rounds = run.default_rounds(names)
                self.assertGreaterEqual(rounds, 9)
                jobs = list(run.schedule(names, connections, workers, rounds))
                replay = audit_spread.schedule(names, rounds, workers)
                self.assertEqual([list(job) for job in jobs], list(replay))
                cells = defaultdict(lambda: [[] for _ in range(rounds)])
                for index, c, n, name in jobs:
                    cells[c, n][index].append(name)
                self.assertEqual(set(cells), set(product(connections, workers)))
                for rows in cells.values():
                    for row in rows:
                        self.assertCountEqual(row, names)
                    count = rounds // size
                    for position in zip(*rows, strict=True):
                        self.assertEqual(Counter(position), dict.fromkeys(names, count))
                    edges = Counter(pair for row in rows for pair in pairwise(row))
                    self.assertEqual(edges, dict.fromkeys(permutations(names, 2), count))

    def test_round_boundaries_cover_every_distinct_predecessor_once_per_cycle(self):
        for size in range(3, len(audit_spread.ARMS) + 1):
            names = audit_spread.ARMS[:size]
            pairs = Counter(permutations(names, 2))
            rounds = 2 * len(pairs) + 1
            with self.subTest(servers=size):
                jobs = list(run.schedule(names, [512], [1], rounds))
                replay = audit_spread.schedule(names, rounds, [1], [512])
                self.assertEqual([list(job) for job in jobs], list(replay))
                boundaries = [(left[-1], right[-1]) for left, right in pairwise(jobs) if left[0] != right[0]]
                self.assertEqual(Counter(boundaries[:len(pairs)]), pairs)
                self.assertEqual(Counter(boundaries[len(pairs):]), pairs)

    def test_grid_avoids_repeating_a_server_when_another_can_start(self):
        names = audit_spread.ARMS
        count = len(names)
        jobs = list(run.schedule(names, audit_spread.CONNECTIONS, [1, 2], run.default_rounds(names)))
        edges = Counter()
        for i in range(count, len(jobs), count):
            previous, first = jobs[i - 1][-1], jobs[i][-1]
            edges[previous, first] += 1
            if previous == first:
                remaining = {job[-1] for job in jobs[i::count] if job[0] == jobs[i][0]}
                self.assertEqual(remaining, {previous})
        self.assertTrue(set(permutations(names, 2)) <= edges.keys())

    def test_only_fresh_comparisons_require_complete_blocks(self):
        argv = ["run.py", "build", "out", "--server-cpus", "0", "--load-cpus", "1", "--connections", "64"]
        saved = dict(rounds=9, connections=[64], workers=[1], hardware={"load_cpus": [1]})
        with (patch.dict(os.environ, {"QQ_BIN": ""}), patch.object(run, "verify"),
              patch.object(run, "read") as manifest, patch.object(run, "read_settings", return_value=saved),
              patch.object(run, "capture_runtime", side_effect=RuntimeError("runtime setup reached")),
              patch.object(run, "workload", wraps=run.workload) as workload):
            for size, rounds, block, suggested in ((2, 9, 2, 10), (3, 9, 6, 12), (4, 9, 4, 12),
                                                   (5, 11, 10, 10), (6, 9, 6, 12)):
                manifest.return_value = {"arms": dict.fromkeys(audit_spread.ARMS[:size])}
                options = ["--comparison", "--rounds", str(rounds)]
                with (self.subTest(servers=size), patch.object(sys, "argv", argv + options),
                      patch.object(sys, "stderr") as stderr):
                    with self.assertRaises(SystemExit) as stopped:
                        run.main()
                    self.assertEqual(stopped.exception.code, 2)
                    diagnostic = stderr.write.call_args.args[0]
                    self.assertIn(f"complete blocks of {block} rounds", diagnostic)
                    self.assertIn(f"Use --rounds {suggested} or omit --rounds.", diagnostic)
                    workload.assert_not_called()

            for options, rounds in ((["--comparison"], 12), (["--comparison", "--rounds", "18"], 18),
                                    (["--rounds", "9"], 9), (["--comparison", "--resume"], 9)):
                with self.subTest(options=options), patch.object(sys, "argv", argv + options):
                    workload.reset_mock()
                    with self.assertRaisesRegex(RuntimeError, "runtime setup reached"):
                        run.main()
                    self.assertEqual(workload.call_count, rounds)

    def test_selected_grid_balances_rounds_and_matches_independent_replay(self):
        names = audit_spread.ARMS[:3]
        connections, workers = [512, 4096], [2]
        run.check_grid(connections, workers, [12, 13])
        rounds = run.default_rounds(names)
        jobs = list(run.schedule(names, connections, workers, rounds))
        self.assertEqual([list(job) for job in jobs], list(audit_spread.schedule(names, rounds, workers, connections)))
        self.assertEqual(Counter((c, n) for _, c, n, _ in jobs), {(c, 2): rounds * len(names) for c in connections})
        for c in connections:
            rows = [[name for r, k, _, name in jobs if (r, k) == (i, c)] for i in range(rounds)]
            for position in zip(*rows, strict=True):
                self.assertEqual(Counter(position), dict.fromkeys(names, rounds // len(names)))

    def test_saved_grid_rejects_noncanonical_or_unavailable_values(self):
        for connections, workers in (([], [1]), ([128], [1]), ([4096, 64], [1]),
                                     ([512, 512], [1]), ([512], [True]), ([512], [3])):
            with self.subTest(connections=connections, workers=workers):
                with self.assertRaisesRegex(ValueError, "selection"):
                    run.check_grid(connections, workers, [12, 13])


if __name__ == "__main__":
    unittest.main()
