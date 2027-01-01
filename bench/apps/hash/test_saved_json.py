"""Check ambiguity at the saved hash benchmark record boundaries."""
import json
import os
import shlex
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import hash_build
import hash_references as refs
import hash_report
import run
from test_references import ReferenceFixture


class SavedJsonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def saved_result(self):
        file = hash_report.write_report(self.work, dict(variant="small", workers=1, samples=[{"ns": 800}]))
        result = self.work / "results" / file
        receipt = result.with_suffix(".receipt.json")
        return result, receipt

    def test_equal_medians_and_spreads_print_identically(self):
        # Two different series with median 100.0005 ms and IQR 0.1005 ms.
        mode = "--no-fsync"
        samples = []
        for name, delta, low in (("qq", 1, 99_950_245), ("c", 2, 99_950_250)):
            ns = [low] * 5 + [100_000_500 - delta, 100_000_500 + delta] * 2 + [low + 100_500] * 5
            samples.extend(dict(binary=name, mode=mode, round=i, ns=t, rss_kib=800) for i, t in enumerate(ns))
        peaks = {name: {mode: 800} for name in ("qq", "c")}
        hash_report.write_report(self.work, dict(variant="small", workers=1, samples=samples, vmhwm_kib=peaks))
        [(_, data)] = hash_report.read_reports(self.work)
        with redirect_stdout(StringIO()) as output:
            hash_report.print_summary(data, peaks, [mode])
        rows = [line.split()[:3] for line in output.getvalue().splitlines()[2:]]
        self.assertEqual(rows, [[name, "100.000", "0.100"] for name in peaks])

    def test_paired_elapsed_medians_follow_saved_rounds_and_modes(self):
        # Equal marginal times, opposite paired results. Save each series in ascending time order.
        modes = run.MODES
        peaks = {name: dict.fromkeys(modes, 800) for name in ("qq", "c")}
        samples = []
        for mode, shift in zip(modes, (1, -1), strict=True):
            for name in peaks:
                for i in range(12):
                    elapsed = 1_000_000 << ((i + (shift if name == "c" else 0)) % 3)
                    samples.append(dict(binary=name, mode=mode, round=i, ns=elapsed, rss_kib=800))
        samples.sort(key=lambda s: s["ns"])
        hash_report.write_report(self.work, dict(variant="small", workers=1, samples=samples, vmhwm_kib=peaks))
        [(_, data)] = hash_report.read_reports(self.work)
        with redirect_stdout(StringIO()) as output:
            hash_report.print_summary(data, peaks, modes)
        _, header, qq, ref = output.getvalue().splitlines()
        self.assertEqual(header.count("median qq/ref"), 2)
        self.assertEqual(qq.split()[5::5], ["-", "-"])
        self.assertEqual(ref.split()[5::5], ["0.5", "2"])

    def test_replacement_keeps_an_existing_pair_in_view(self):
        result, receipt = self.saved_result()
        replace = os.replace

        def observe(src, dst, **kwargs):
            replace(src, dst, **kwargs)
            self.assertTrue(result.exists() or receipt.exists())

        with patch.object(hash_report.os, "replace", side_effect=observe):
            self.saved_result()

    def test_interrupted_backup_cannot_drop_a_comparison(self):
        pair = self.saved_result()
        hash_report.write_report(self.work, dict(variant="edge", workers=1, samples=[]))
        backups = [path.with_name(f".{path.name}.{'a' * 24}.bak") for path in pair]
        for path, backup in zip(pair, backups, strict=True):
            path.rename(backup)
        with self.assertRaisesRegex(ValueError, "missing result file"):
            hash_report.read_reports(self.work)
        self.saved_result()
        self.assertEqual(len(hash_report.read_reports(self.work)), 2)

    def test_saved_sample_is_unambiguous_even_with_matching_digest(self):
        result, receipt = self.saved_result()
        data = result.read_text().replace('"ns": 800', '"ns": 100, "ns": 800', 1)
        result.write_text(data)
        proof = json.loads(receipt.read_bytes())
        proof["result_sha256"] = hash_report.digest(result)
        receipt.write_text(json.dumps(proof))
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            hash_report.read_reports(self.work)

    def test_saved_receipt_identity_is_unambiguous(self):
        _, receipt = self.saved_result()
        receipt.write_text(receipt.read_text().replace('"workers": 1', '"workers": 2, "workers": 1', 1))
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            hash_report.read_reports(self.work)

    def test_receipt_preserves_types_even_when_python_values_compare_equal(self):
        report = dict(variant="small", workers=1, cpus=[0], samples=[])
        file = hash_report.write_report(self.work, report)
        receipt = (self.work / "results" / file).with_suffix(".receipt.json")
        proof = json.loads(receipt.read_bytes())
        identity = dict(reversed(proof["identity"].items()))
        proof["identity"] = identity
        receipt.write_text(json.dumps(proof))
        self.assertEqual(hash_report.read_reports(self.work), [(file, report)])
        for change in (dict(workers=True), dict(workers=1.0), dict(cpus=[False])):
            with self.subTest(change=change):
                proof["identity"] = identity | change
                receipt.write_text(json.dumps(proof))
                with self.assertRaisesRegex(ValueError, "result identity mismatch"):
                    hash_report.read_reports(self.work)

    def test_report_checks_saved_inputs_after_formatting(self):
        import test_report

        case = test_report.ReportTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        run.measure(case.args)
        prepare = hash_report.print_preparation
        for path in (case.meta, case.result, case.receipt, case.result.with_name("extra.json")):
            with self.subTest(path=path.name):
                original = path.read_bytes() if path.exists() else None

                def replace_input(info):
                    prepare(info)
                    path.write_bytes(b"{}")

                try:
                    with (patch.object(hash_report, "print_preparation", replace_input),
                          redirect_stdout(StringIO()) as log):
                        with self.assertRaises(ValueError):
                            run.report(case.args)
                    self.assertEqual(log.getvalue(), "")
                finally:
                    if original is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(original)
        run.report(case.args)

    def test_prepared_host_is_unambiguous(self):
        prepared = self.work / "prepared.json"
        data = dict(host_cpus=[0], host={"runtime_settings_sha256": "0" * 64},
                    sources={}, base=None, qq_compiler={"version": "qq test"})
        prepared.write_text(json.dumps(data).replace('"host_cpus": [0]', '"host_cpus": [], "host_cpus": [0]', 1))
        with patch.object(run, "verified_binaries", return_value={}):
            with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
                run.prepared_state(self.work, live_runtime=False)

    def test_build_receipt_is_unambiguous_even_with_matching_digest(self):
        receipt = self.work / "qq.json"
        binary = self.work / "bin" / "qq"
        binary.parent.mkdir()
        binary.write_bytes(b"qq")
        digest = hash_report.digest(binary)
        proof = dict(schema=1, compiler="test", target="native", release=True, source_sha256="0" * 64,
                     artifact_sha256=digest, artifact_bytes=2, reachable_trust_count=0, reachable_extern_count=0)
        receipt.write_text(json.dumps(proof).replace('"target": "native"', '"target": "c11", "target": "native"', 1))
        command = hash_build.qq_command("$QQ_BIN", Path("$REPO"), Path("$WORK"))
        program = dict(command=shlex.join(command), bytes=2, sha256=digest, receipt_sha256=hash_report.digest(receipt))
        info = dict(binaries={"qq": program}, qq_compiler={"version": "qq test"},
                    qq_safety=dict.fromkeys(hash_build.ROOT_CHECKS + hash_build.GRAPH_COUNTS, 0))
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            hash_build.verify_qq_build(self.work, info)


class SavedReferenceJsonTest(ReferenceFixture, unittest.TestCase):
    def duplicate_build_time(self, original):
        label = b'"build_ns": 100'
        before, field, after = original.rpartition(label)
        self.assertEqual(field, label)
        return before + b'"build_ns": 900, ' + field + after

    def test_donor_preparation_is_unambiguous(self):
        raw = self.duplicate_build_time(self.save(self.first))
        (self.donor / "prepared.json").write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            refs.read_references(self.donor, ("c",), self.sources, self.host)

    def test_reference_receipt_is_unambiguous_even_with_matching_digests(self):
        original, rows = self.read(self.first)
        self.copy.mkdir()
        manifest = self.copy / refs.REFERENCE_MANIFEST
        manifest.write_bytes(self.duplicate_build_time(original))
        digest = hash_report.digest(manifest)
        receipt = rows["c"]["reference_build"]
        receipt["donor_sha256"] = digest
        receipt["origin"]["prepared_sha256"] = digest
        prepared = dict(self.first, binaries={"qq": self.first["binaries"]["qq"], **rows})
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            refs.verify_references(self.copy, prepared)
