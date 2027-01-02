"""Check that test-local registrations use the same rules as explicit CI jobs."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ci_registry
from ci_regressions import select_shard

CI_SUITE = ()


class Discovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bench = Path(tmp.name)
        directory = self.bench / "ci_registry"
        directory.mkdir()
        self.enterContext(patch.object(ci_registry, "__file__", str(directory / "__init__.py")))
        self.enterContext(patch.dict(ci_registry._MIN_SUITES, {}, clear=True))
        self.registry = ci_registry.Registry("shell driver", "seed driver", self.bench)
        self.jobs = {"test_sdk_catalog_path": [], "test_sdk_configured_path": []}

    def write(self, stem, source):
        (self.bench / f"{stem}.py").write_text(source, encoding="utf-8")

    def test_literal_commands_without_imports(self):
        self.write("test_noise", '# CI_SUITE = "sh"\ntext = "CI_SUITE = unknown"')
        self.write("other", 'CI_SUITE = "sh"')
        self.write("test_z", 'CI_SUITE: str = "pair"\nraise RuntimeError()')
        self.write("test_a", 'CI_SUITE = ("both", "--std", "two words")\nimport unavailable')
        self.write("test_none", 'CI_SUITE = ()')
        self.write("test_seed", 'CI_SUITE = "qqc"')
        self.registry.discover(self.jobs)
        self.assertEqual(list(self.jobs)[2:], ["test_a", "test_none", "test_seed", "test_z"])
        self.assertEqual(self.jobs["test_a"], [sys.executable, "bench/test_a.py", "--qq", "shell driver",
                                              "--qqc", "seed driver", "--std", "two words"])
        self.assertEqual(self.jobs["test_z"][2:], ["--stage0", "seed driver", "--selfhost", "shell driver"])
        self.assertEqual(self.jobs["test_none"][2:], [])
        self.assertEqual(self.jobs["test_seed"][2:], ["--qqc", "seed driver"])

    def test_ambiguous_declarations(self):
        for source in ('CI_SUITE = "typo"', 'CI_SUITE = "sh"\nCI_SUITE = ()', 'CI_SUITE = other = "pair"',
                       'if flag: CI_SUITE = "both"', 'CI_SUITE = ("sh", call())', 'CI_SUITE = ["qqc"]',
                       'CI_SUITE = opt()', 'CI_SUITE: str', 'CI_SUITE = ("pair", 1)'):
            with self.subTest(source=source):
                self.write("test_bad", source)
                with self.assertRaisesRegex(ValueError, "test_bad.py: .*CI_SUITE"):
                    self.registry.discover(self.jobs)

    def test_existing_jobs_and_duplicate_compilers(self):
        self.write("test_one", 'CI_SUITE = ("sh", "shell driver")')
        with self.assertRaisesRegex(ValueError, "repeated compiler"):
            self.registry.discover(self.jobs)
        self.write("test_one", 'CI_SUITE = "sh"')
        self.jobs["test_one"] = []
        with self.assertRaisesRegex(ValueError, "duplicate suite test_one"):
            self.registry.discover(self.jobs)


class Shards(unittest.TestCase):
    def test_duration_balance_across_different_inventories(self):
        # Four workers see different subsets, even among the longest jobs.
        # Removing the optional suite before balancing would move common jobs.
        times = dict(optional=10, a=9, b=8, c=7, d=6, e=5, f=4, g=3)
        common = list("gfedcba")
        with patch("ci_regressions.SUITE_SECONDS", times, create=True):
            left = [list(select_shard(common + ["optional"], i, 4)) for i in range(1, 5)]
            self.assertCountEqual([item for part in left for item in part], times)
            self.assertEqual([sum(times[name] for name in part) for part in left], [13] * 4)
            right = [list(select_shard(reversed(common), i, 4)) for i in range(1, 5)]
            for full, reduced in zip(left, right):
                self.assertEqual(reduced, [name for name in reversed(full) if name != "optional"])

    def test_different_runner_inventories(self):
        # A runner may discover extra tools or list the same suites in another order.
        jobs = {}
        with tempfile.TemporaryDirectory() as tmp:
            registry = ci_registry.Registry("shell driver", "seed driver", Path(tmp))
            registry.discover(jobs)
        first = list(select_shard(jobs, 1, 2))
        other = ["optional_tool", *reversed(jobs)]
        second = [name for name in select_shard(other, 2, 2) if name in jobs]
        self.assertTrue(first and second)
        self.assertCountEqual([*first, *second], jobs)
        assigned = set(first)
        self.assertEqual(first, [name for name in jobs if name in assigned])
        self.assertEqual(second, [name for name in reversed(jobs) if name not in assigned])

        # The suite count alone cannot detect losing a compiler import graph.
        imports = [jobs[name][2:] for name in (*first, *second)
                   if jobs[name][1] == "bench/test_scfg_stdlib_cutover.py" and "--imports-only" in jobs[name]]
        self.assertCountEqual(imports, [[*registry.pair, "--imports-only", part] for part in ("main", "c11", "mir")])


if __name__ == "__main__":
    unittest.main()
