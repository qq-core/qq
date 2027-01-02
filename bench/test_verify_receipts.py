#!/usr/bin/env python3
"""Check receipt validation with and without Python assertions."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ci_registry import Registry, Variant
from ci_registry.backends import suites as backend_suites
from direct_host import verified_artifact
from verify_hosted_compiler import COMPILER_GROUPS, check_linux_compiler, run_child
from verify_output import run_probe
from verify_receipts import check_receipt_schema, replay_counts


def verified_receipt(data, target, release):
    return dict(
        schema=1, compiler="qq test", target=target, release=release,
        source_sha256="0123456789abcdef" * 4, artifact_sha256=hashlib.sha256(data).hexdigest(),
        artifact_bytes=len(data), bounds_proved=0, bounds_retained=2,
        reachable_trust_count=0, reachable_extern_count=0, backend_verified=True,
        verified_functions=2, verified_instructions=9, verified_branches=0,
        verified_syscalls=0, verified_indirect_calls=0,
    )


class ReceiptSchema(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.artifact = Path(folder.name) / "image"
        data = bytearray(64)
        data[:7] = b"\x7fELF\x02\x01\x01"
        data[18:20] = b"\x3e\0"
        self.artifact.write_bytes(data)
        self.target = "x86_64-linux"
        self.verified = verified_receipt(data, self.target, True)
        self.ordinary = dict(self.verified, backend_verified=False, verified_functions=0, verified_instructions=0)

    def check(self, receipt, verified=True):
        check_receipt_schema(receipt, self.artifact, self.target, verified)

    def test_verification_evidence(self):
        self.check(self.verified)
        self.check(self.ordinary, verified=False)
        for receipt, verified, message in (
            (self.ordinary, True, "verification flag"),
            (dict(self.verified, backend_verified=1), True, "verification flag"),
            (dict(self.verified, verified_functions=0), True, "no functions or instructions"),
            (dict(self.verified, verified_instructions=0), True, "no functions or instructions"),
            (dict(self.ordinary, verified_indirect_calls=1), False, "contains verifier counts"),
        ):
            with self.subTest(receipt=receipt, verified=verified):
                with self.assertRaisesRegex(ValueError, message):
                    self.check(receipt, verified)

    def test_numeric_and_identity_fields(self):
        for key, value, message in (
            ("schema", True, "invalid receipt schema"),
            ("schema", 2, "unsupported receipt schema"),
            ("verified_instructions", 9.0, "verified_instructions"),
            ("verified_branches", -1, "verified_branches"),
            ("bounds_proved", 1 << 64, "bounds_proved"),
            ("compiler", "", "invalid receipt compiler"),
            ("target", "aarch64-linux", "does not match"),
            ("release", 1, "release flag"),
            ("source_sha256", None, "source digest"),
            ("source_sha256", "A" * 64, "source digest"),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(ValueError, message):
                    self.check(dict(self.verified, **{key: value}))

    def test_machine_stack_fields(self):
        raw = dict(self.verified, target="aarch64-raw")
        capped = dict(raw, machine_stack_limit_bytes=128, machine_stack_peak_bytes=96,
                      machine_stack_exception_frames_excluded=True)
        for target in ("aarch64-raw", "riscv32-raw", "thumbv7em-raw"):
            with self.subTest(target=target):
                check_receipt_schema(dict(capped, target=target), self.artifact, target, True, stack_limit=128)
        check_receipt_schema(raw, self.artifact, "aarch64-raw", True)
        check_receipt_schema(dict(raw, target="riscv32-raw"), self.artifact, "riscv32-raw", True)
        missing_peak = dict(capped)
        del missing_peak["machine_stack_peak_bytes"]
        for receipt, limit, message in (
            (raw, 128, "missing machine stack fields"),
            (missing_peak, 128, "incorrect receipt fields"),
            (dict(capped, machine_stack_limit_bytes=128.0), 128, "invalid receipt machine_stack_limit_bytes"),
            (dict(capped, machine_stack_peak_bytes=True), 128, "invalid receipt machine_stack_peak_bytes"),
            (dict(capped, machine_stack_peak_bytes=129), 128, "machine stack peak exceeds its limit"),
            (dict(capped, machine_stack_exception_frames_excluded=1), 128, "must exclude machine stack"),
            (capped, 129, "does not match the requested limit"),
        ):
            with self.subTest(receipt=receipt, limit=limit):
                with self.assertRaisesRegex(ValueError, message):
                    check_receipt_schema(receipt, self.artifact, raw["target"], True, stack_limit=limit)
        with self.assertRaisesRegex(ValueError, "missing machine stack fields"):
            check_receipt_schema(dict(raw, target="thumbv7em-raw"), self.artifact, "thumbv7em-raw", True)
        with self.assertRaisesRegex(ValueError, "require a verified bare-metal receipt"):
            check_receipt_schema(dict(capped, target=self.target), self.artifact, self.target, True)
        with self.assertRaisesRegex(ValueError, "require a verified bare-metal receipt"):
            check_receipt_schema(dict(capped, backend_verified=False), self.artifact, raw["target"], False)

    def test_envelope_and_artifact(self):
        missing = dict(self.verified)
        del missing["verified_indirect_calls"]
        for receipt, message in (
            (missing, "incorrect receipt fields"),
            (dict(self.verified, unknown=0), "incorrect receipt fields"),
            ([self.verified], "must be a JSON object"),
        ):
            with self.assertRaisesRegex(ValueError, message):
                self.check(receipt)
        old = self.artifact.read_bytes()
        self.artifact.write_bytes(b"!" + old[1:])
        with self.assertRaisesRegex(ValueError, "artifact digest"):
            self.check(self.verified)
        self.artifact.write_bytes(old[:-1])
        with self.assertRaisesRegex(ValueError, "artifact size"):
            self.check(self.verified)

    def test_raw_data_boundary(self):
        probe = self.artifact.with_name("unused-probe")
        for data, suffix, message in (
            (b"CODEtail", b"", "does not end with the fixture data"),
            (b"CODEtail", b"else", "does not end with the fixture data"),
            (b"tail", b"tail", "invalid code size 0"),
            (b"CODEXtail", b"tail", "invalid code size 5"),
        ):
            with self.subTest(data=data, suffix=suffix):
                self.artifact.write_bytes(data)
                with self.assertRaisesRegex(ValueError, message):
                    replay_counts(probe, "riscv32-raw", self.artifact, self.verified, raw_data=suffix)

    def test_mir_test_drivers(self):
        from mir_driver import check_tests, run_tests

        source = self.artifact.with_suffix(".qq")
        source.write_text('test r#"a "quote""#: assert(true)\ntest "next": assert(true)\n')
        case = dict(file=str(source), name='a "quote"', ok=True)
        row = dict(target=self.target, release=True, backend_verified=True, verified_drivers=1,
                   total=2, passed=2, failed=0, cases=[case, dict(case, name="next")])

        def check(**changes):
            return check_tests(json.dumps(row | changes), [str(source)], self.target, verify_output=True)

        sibling = source.with_name("sibling.qq")
        sibling.write_text(source.read_text())
        other = dict(row, cases=[dict(c, file=str(sibling)) for c in row["cases"]])
        with patch("mir_driver.run", side_effect=map(json.dumps, (row, other))):
            self.assertEqual(run_tests("qq", self.target, [str(source), str(sibling)], verify_output=True), 4)
        if sys.platform == "linux":
            raw = source.with_name(os.fsdecode(b"caf\xe9.qq"))
            utf8 = source.with_name(os.fsdecode(b"caf\xc3\xa9.qq"))
            for item in (raw, utf8):
                item.write_bytes(source.read_bytes())
            cases = [dict(c, file=str(source.with_name("café.qq"))) for c in row["cases"]]
            report = json.dumps(dict(row, cases=cases))
            self.assertEqual(check_tests(report, [str(raw)], "interp", verify_output=False), 2)
            with patch("mir_driver.run", return_value=report):
                self.assertEqual(run_tests("qq", self.target, [str(raw), str(utf8)], verify_output=True), 4)
            merged = dict(row, cases=cases * 2, total=4, passed=4)
            with self.assertRaises(ValueError):
                check_tests(json.dumps(merged), [str(raw), str(utf8)], self.target, verify_output=False)
        for change in (dict(cases=[case], passed=1, total=1),
                       dict(backend_verified=False), dict(verified_drivers=True), dict(target="wasm32")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(**change)

    def test_direct_driver_receipt(self):
        def check(row, target=self.target, release=True):
            return verified_artifact(json.dumps(row), self.artifact, target, release)

        check(self.verified)
        missing = dict(self.verified)
        del missing["verified_branches"]
        for row, field in ((missing, "incorrect receipt fields"),
                           (dict(self.verified, verified_syscalls=False), "verified_syscalls"),
                           (dict(self.verified, verified_indirect_calls=1 << 64), "verified_indirect_calls"),
                           (dict(self.verified, source_sha256=""), "source digest")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                check(row)
        with self.assertRaises(ValueError):
            check(self.verified, release=False)
        with self.assertRaisesRegex(ValueError, "CPU"):
            check(dict(self.verified, target="aarch64-linux"), "aarch64-linux")

    def test_direct_wasi_counts(self):
        # One empty function with only the final end instruction.
        module = bytes.fromhex("0061736d 01000000 010401600000 03020100 0a040102000b")
        self.artifact.write_bytes(module)
        target = "wasm32-wasi"
        proof = dict(verified_receipt(module, target, True), verified_functions=1, verified_instructions=1)
        verified_artifact(json.dumps(proof), self.artifact, target, True)
        proof["verified_instructions"] += 1
        with self.assertRaisesRegex(ValueError, "module counts"):
            verified_artifact(json.dumps(proof), self.artifact, target, True)

    def test_hosted_child_receipt_and_bytes_must_agree(self):
        root = self.artifact.parent
        compiler = root / "compiler"
        data = self.artifact.read_bytes()
        compiler.write_bytes(data)
        compiler.with_suffix(".child").write_bytes(data)
        reference = compiler.with_suffix(".reference")
        args = (root / "qq", root / "probe", root, self.target, compiler, {}, True)
        expected = self.verified
        wrong_counts = dict(expected, verified_instructions=10)
        for receipt, reference_data, stderr, diagnostic in (
            (wrong_counts, data, b"", "fixture receipt differs"),
            (expected, data + b"!", b"", "fixture bytes differ"),
            (expected, data, b"warning\n", "fixture build exit 0, stderr"),
        ):
            with self.subTest(diagnostic=diagnostic):
                reference.write_bytes(reference_data)
                result = subprocess.CompletedProcess([], 0, json.dumps(receipt).encode(), stderr)
                with (patch("verify_hosted_compiler.direct_runner", return_value=()),
                      patch("verify_hosted_compiler.build_receipt", return_value=expected),
                      patch("verify_hosted_compiler.subprocess.run", return_value=result),
                      self.assertRaisesRegex(ValueError, diagnostic)):
                    check_linux_compiler(*args)

    def test_hosted_ci_runs_each_linux_compiler_group(self):
        jobs = backend_suites(Registry("qq", "qqc", self.artifact.parent))
        groups = [job.args[job.args.index("--group") + 1] for _, job in jobs
                  if isinstance(job, Variant) and job.script == "verify_output" and "--run-hosted-linux" in job.args]
        families = (("x86_64-windows", "x86_64-linux"), ("aarch64-linux", "aarch64"), ("riscv64-linux",))
        self.assertCountEqual([COMPILER_GROUPS[group] for group in groups],
                              [(targets, release) for targets in families for release in (True, False)])

    def test_hosted_child_must_run_the_division_case(self):
        root = self.artifact.parent
        source = root / "fixture.qq"
        for release in (False, True):
            with self.subTest(release=release):
                bounds_site = b" (bounds) at fixture.qq:4" if release else b""
                runs = (
                    subprocess.CompletedProcess([], 0, b"164\n", b""),
                    subprocess.CompletedProcess([], 1, b"", b"qq trap 0x05" + bounds_site + b"\n"),
                    subprocess.CompletedProcess([], 0, b"164\n", b""),
                )
                with (patch("verify_hosted_compiler.subprocess.run", side_effect=runs),
                      self.assertRaisesRegex(ValueError, "division.*expected")):
                    run_child((), self.artifact, source, release, root, {})


class VerifierProbeResult(unittest.TestCase):
    def test_rejection_must_match_verifier_diagnostic(self):
        expected = "invalid instruction"
        diagnostic = f"error[verify-output]: {expected} at offset 0x4"
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            for status, stderr, failure in (
                (1, diagnostic, None),
                (0, "", "expected failure"),
                (1, "read error", "read error"),
                (1, diagnostic.replace(expected, "invalid section"), expected),
            ):
                with self.subTest(status=status, stderr=stderr):
                    result = subprocess.CompletedProcess([], status, "OK", stderr)
                    with patch("verify_output.subprocess.run", return_value=result):
                        args = (tmp / "probe", "x86_64-linux", b"fixture", tmp, "result", expected)
                        if failure is None:
                            self.assertEqual(run_probe(*args), diagnostic)
                        else:
                            with self.assertRaisesRegex(AssertionError, failure):
                                run_probe(*args)


if __name__ == "__main__":
    if __debug__:
        subprocess.run([sys.executable, "-B", "-O", __file__, *sys.argv[1:]], check=True)
    unittest.main()
