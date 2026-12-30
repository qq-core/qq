"""Checks for the search runner's conservative cache limits."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import run

CACHE_PAGES = dict(page_size=4096, byte=1000, repo=850)


def sample(name, pages, resident):
    return dict(name=name, ns=1, peak_kib=4, involuntary_switches=0,
                input_blocks=0, resident=resident, pages=pages)


class CacheState(unittest.TestCase):
    def test_tier_limit_for_cold_and_warm_runs(self):
        for cache in ("cold", "warm"):
            with self.subTest(cache=cache):
                at_limit = sample("qq", 1000, 8 if cache == "cold" else 992)
                above_limit = sample("qq", 1000, 9 if cache == "cold" else 991)
                run.validate_sample(at_limit, "repo", cache, CACHE_PAGES)
                run.validate_sample(above_limit, "byte", cache, CACHE_PAGES)
                with self.assertRaisesRegex(ValueError, "9 pages outside target in the full tree, limit 8"):
                    run.validate_sample(above_limit, "repo", cache, CACHE_PAGES)

    def test_replay_rejects_wrong_full_tree_page_count(self):
        cohort = {"host": {"pagesize": 4096}, "rounds": {"repo": run.BLOCK}}
        row = dict(cohort=cohort, index=0, mode="repo", query="literal", cache="warm",
                   vmhwm_kib={"qq": 8, "rg": 4},
                   samples=[sample("qq", 1000, 1000), sample("rg", 1000, 1000)])
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "repo-literal-warm.jsonl"
            path.write_text(json.dumps(row) + "\n")
            self.assertEqual(run.read_rounds(path, cohort, ("qq", "rg"), CACHE_PAGES), [row])
            row["samples"][1].update(pages=999, resident=999)
            path.write_text(json.dumps(row) + "\n")
            with self.assertRaisesRegex(ValueError, "Unexpected full-tree page count, got 999, expected 1000"):
                run.read_rounds(path, cohort, ("qq", "rg"), CACHE_PAGES)

    def test_projection_rounds_each_file_and_includes_ignore_rules(self):
        with TemporaryDirectory() as tmp:
            tree = Path(tmp)
            (tree / "drivers/net").mkdir(parents=True)
            run.fixtures.add_rules(tree)
            (tree / "empty.c").touch()
            (tree / "exact.c").write_bytes(b"a" * 4)
            (tree / "partial.c").write_bytes(b"b" * 5)
            (tree / "excluded.dts").write_bytes(b"c" * 9)
            visited = {}
            tree_hash, pages = run.fixtures.scan_projection(
                tree, 4, lambda rel, data, repo: visited.update({rel: (len(data), repo)})
            )
            self.assertEqual((tree_hash, pages), run.fixtures.scan_projection(tree, 4))
            rule_pages = sum(1 + (len(rule) - 1) // 4 for rule in run.fixtures.RULES.values())
            self.assertEqual(pages, dict(page_size=4, byte=rule_pages + 6, repo=rule_pages + 3))
            self.assertEqual(visited,
                             {"empty.c": (0, True), "exact.c": (4, True), "partial.c": (5, True),
                              "excluded.dts": (9, False)})


    def test_replay_rejects_a_smaller_tree_with_matching_digests(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            tree = work / "linux"
            (tree / "drivers/net").mkdir(parents=True)
            run.fixtures.add_rules(tree)
            data = b"spin_lock\nEXPORT_SYMBOL(x)\nstart_kernel(void)\nstruct test {\n"
            (tree / "one.c").write_bytes(data)
            tree_hash, pages = run.fixtures.scan_projection(tree, 4096)
            results = {}
            for name in run.fixtures.REFERENCE_CASES:
                count = 4 if name == "coverage" else 1
                expected = run.fixtures.canonical({b"one.c": count})
                for mode in run.TIERS:
                    path = work / f"{mode}-{name}.out"
                    path.write_bytes(expected)
                results[name] = dict(files=1, lines=count, sha256=run.digest(path))
            tier = dict(files=1, bytes=len(data), results=results)
            corpus = dict(tree_sha256=tree_hash, cache_pages=pages, tiers=dict.fromkeys(run.TIERS, tier),
                          queries={k: list(v) for k, v in run.fixtures.QUERIES.items()},
                          url=run.fixtures.URL, archive_sha256=run.fixtures.SHA256)
            (work / "sample").touch()
            programs = ["qq", "rg"]
            coverage = dict(programs=programs, workers=1)
            info = dict(vs_rg=True, programs=programs, sources={}, launcher_sha256=run.digest(work / "sample"),
                        coverage=dict.fromkeys(run.TIERS, coverage), corpus=corpus)
            with (patch("run.verify_prepared_qq"), patch("run.snapshot", return_value={}),
                  patch("run.verify_executables"), self.assertRaisesRegex(ValueError, "Linux projection")):
                run.verify(work, info)

    def test_projection_rejects_equal_bytes_with_shared_cache_pages(self):
        with TemporaryDirectory() as tmp:
            tree = Path(tmp)
            (tree / "drivers/net").mkdir(parents=True)
            run.fixtures.add_rules(tree)
            first = tree / "a.c"
            second = tree / "b.c"
            for path in (first, second):
                path.write_bytes(b"spin_lock\n")
            run.fixtures.scan_projection(tree, 4096)

            second.unlink()
            second.hardlink_to(first)
            with self.assertRaisesRegex(ValueError, r"Unexpected hardlink a\.c"):
                run.fixtures.scan_projection(tree, 4096)


if __name__ == "__main__":
    unittest.main()
