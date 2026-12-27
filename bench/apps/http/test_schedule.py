"""Check the full HTTP grid without running any servers."""
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import pairwise, permutations, product
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import audit_spread
import run
from apps import flagship


class ScheduleTest(unittest.TestCase):
    def test_selected_compiler_cannot_schedule_reference_only_build(self):
        argv = ["run.py", "build", "out", "--server-cpus", "0", "--load-cpus", "0", "--connections", "64"]
        with (patch.object(sys, "argv", argv), patch.dict(os.environ, {"QQ_BIN": "selected-qq"}),
              patch.object(run, "read", return_value={"arms": {"hyper": {}}}), patch.object(run, "verify"),
              patch.object(run, "hardware", side_effect=AssertionError("reference-only run reached setup"))):
            with self.assertRaisesRegex(ValueError, "requires a qq server in the build"):
                run.main()

    def test_resume_and_sample_publication_require_matching_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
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
            hardware = {"server_cpus": [0], "load_cpus": [1]}
            with (patch.dict(os.environ, {"QQ_BIN": "", "LD_BIND_NOW": ""}), patch.object(run, "verify"),
                  patch.object(run, "hardware", return_value=hardware), patch.object(run, "tool", return_value=tool),
                  patch("apps.runtime.linked_libraries", return_value=[]) as linked,
                  patch.object(sys, "argv", argv)):
                with self.assertRaises(SystemExit) as stopped:
                    run.main()
                self.assertEqual(stopped.exception.code, 75)
                self.assertEqual([call.args[0] for call in linked.call_args_list],
                                 [build / "qq", build / "measure", oha])
                saved = (out / "settings.json").read_bytes()
                argv.append("--resume")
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

                for change, error in ((change_library, "runtime libraries or launch settings changed"),
                                      (change_client, "benchmark executable changed")):
                    with self.subTest(change=change.__name__):
                        def interrupted_sample(*args):
                            args[-1].write_bytes(b"recorded CSV")
                            change()
                            return {}

                        with (patch.object(run, "validate", return_value="control"),
                              patch.object(run, "sample", side_effect=interrupted_sample) as sample):
                            with self.assertRaisesRegex(ValueError, error):
                                run.main()
                            sample.assert_called_once()
                        self.assertEqual((out / "samples.ndjson").read_bytes(), b"")
                        self.assertEqual(list(out.glob("0000.*")), [])
                        linked.return_value = []

    def test_dispatcher_requires_a_reference_before_http_comparison(self):
        http_args = ["build", "out", "--server-cpus", "0", "--load-cpus", "1", "--connections", "64"]
        manifest = {"arms": {"qq": {}}, "tools": {"qq": {"sha256": "pinned", "std": {}}}}
        counts = dict.fromkeys(("root_unsafe_blocks", "root_uses_mem", "root_extern", "reachable_trust_count"), 0)

        def call_runner(command, env):
            self.assertEqual(command[2], flagship.HERE / "http/run.py")
            with (patch.object(sys, "argv", list(map(str, command[2:]))),
                  patch.dict(os.environ, {"QQ_BIN": env["QQ_BIN"]})):
                return run.main()

        dispatcher = ["flagship.py", "--qq", "selected-qq", "http", "--compare", *http_args]
        with (patch.object(flagship, "check_qq", return_value=counts), patch.object(sys, "argv", dispatcher),
              patch.object(flagship.subprocess, "call", side_effect=call_runner),
              patch.object(run, "read", return_value=manifest), patch.object(run, "verify"),
              patch.object(run, "check_compiler"), patch.object(run, "fingerprints", return_value={}),
              patch.object(run, "capture_runtime", side_effect=RuntimeError("workload setup reached"))):
            with self.assertRaisesRegex(ValueError, "at least one reference server"):
                flagship.main()
            manifest["arms"]["hyper"] = {}
            with self.assertRaisesRegex(RuntimeError, "workload setup reached"):
                flagship.main()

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
