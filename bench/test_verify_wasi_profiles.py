#!/usr/bin/env python3
"""Check the Wasmtime job's paired verification and execution profiles."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_verify_programs as gate


class WasiProfiles(unittest.TestCase):
    def test_existing_runtime_fixtures_get_both_profiles(self):
        kinds = set()
        with tempfile.TemporaryDirectory() as name:
            for kind, source, targets, fixture in gate.programs(Path(name).resolve()):
                if gate.WASI not in targets or not fixture:
                    continue
                kinds.add(kind)
                with self.subTest(source=source):
                    rows = {(target, release): samples
                            for target, release, samples in gate.wasi_configurations(source, fixture)}
                    self.assertIn(("aarch64", True), rows)
                    for release in (False, True):
                        self.assertEqual(rows["aarch64-linux", release], ())
                        samples = fixture
                        if kind == "abi":
                            samples = (*fixture, gate.mixed_bounds(gate.WASI, release))
                        self.assertEqual(rows[gate.WASI, release], samples)
        self.assertEqual(kinds, {"app", "std", "abi"})

    def test_reject_missing_or_unexecuted_pairs(self):
        source = "bench/apps/stacks/stacks.qq"
        fixture = (gate.Sample(("input",), b"output\n"),)
        plan = gate.wasi_configurations(source, fixture)
        for i, (target, release, samples) in enumerate(plan):
            if target == "aarch64":
                continue
            with self.subTest(target=target, release=release):
                omitted = plan[:i] + plan[i + 1:]
                with patch.object(gate, "configurations", return_value=omitted):
                    with self.assertRaisesRegex(ValueError, "missing WASI or AArch64 Linux profiles"):
                        gate.wasi_configurations(source, fixture)
                unexpected = () if samples else fixture
                wrong_run = plan[:i] + ((target, release, unexpected),) + plan[i + 1:]
                for invalid in (plan + (plan[i],), wrong_run):
                    with patch.object(gate, "configurations", return_value=invalid):
                        with self.assertRaisesRegex(ValueError, "unexpected or unexercised"):
                            gate.wasi_configurations(source, fixture)


if __name__ == "__main__":
    unittest.main()
