"""Check that the whole-program runner binds a receipt to the canonical executable."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from apps import run


class WholeProgramReceiptTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.exe = Path(temporary.name).resolve() / "qq"
        self.exe.write_bytes(b"qq executable")
        self.receipt = self.exe.with_suffix(".json")
        self.artifact = run.digest(self.exe)
        self.build = dict(
            schema=1, compiler="0.8.21", target="native", release=True,
            source_sha256="f" * 64, artifact_sha256=self.artifact["exe_sha256"],
            artifact_bytes=self.artifact["exe_bytes"], backend_verified=False,
            bounds_proved=0, bounds_retained=3, reachable_trust_count=2, reachable_extern_count=0,
            verified_functions=0, verified_instructions=0, verified_branches=0,
            verified_syscalls=0, verified_indirect_calls=0,
        )

    def source_digest(self, raw, target="native"):
        self.receipt.write_text(raw, encoding="utf-8")
        return run.source_digest(target, {"qq": [self.exe]}, {"qq": self.artifact}, "qq 0.8.21")

    def test_source_digest_keeps_the_exact_target_contract(self):
        self.build["reachable_extern_count"] = 1
        self.assertEqual(self.source_digest(json.dumps(self.build)), self.build["source_sha256"])
        for system, machine, target, alternative, header in (
            ("Linux", "x86_64", "x86_64-linux", "native", b"\x7fELF\x02\x01\x01" + bytes(11) + b"\x3e\0"),
            ("Darwin", "arm64", "aarch64", "native", b"\xcf\xfa\xed\xfe\x0c\0\0\x01" + bytes(4) + b"\x02"),
        ):
            with self.subTest(target=target), patch("platform.system", return_value=system), \
                    patch("platform.machine", return_value=machine):
                self.exe.write_bytes(header.ljust(64, b"\0"))
                self.artifact = run.digest(self.exe)
                self.build.update(target=target, artifact_sha256=self.artifact["exe_sha256"],
                                  artifact_bytes=self.artifact["exe_bytes"])
                raw = json.dumps(self.build)
                self.assertEqual(self.source_digest(raw, target), self.build["source_sha256"])
                with self.assertRaisesRegex(ValueError, "receipt target"):
                    self.source_digest(raw, alternative)

    def test_rejects_ambiguous_incomplete_and_inconsistent_receipts(self):
        raw = json.dumps(self.build)
        incomplete = {key: value for key, value in self.build.items() if key != "bounds_proved"}
        cases = {
            "duplicate field": '{"schema":0,' + raw[1:],
            "missing field": json.dumps(incomplete),
            "boolean schema": json.dumps(dict(self.build, schema=True)),
            "numeric size": json.dumps(dict(self.build, artifact_bytes=float(self.build["artifact_bytes"]))),
            "noncanonical verification flag": json.dumps(dict(self.build, backend_verified=True)),
            "noncanonical verifier count": json.dumps(dict(self.build, verified_instructions=1)),
            "boolean extern count": json.dumps(dict(self.build, reachable_extern_count=False)),
        }
        for name, malformed in cases.items():
            with self.subTest(name=name), self.assertRaises((RuntimeError, ValueError)):
                self.source_digest(malformed)

    def test_rejects_receipt_for_a_replaced_executable(self):
        self.exe.write_bytes(b"new executable")
        with self.assertRaises((RuntimeError, ValueError)):
            self.source_digest(json.dumps(self.build))

    def test_rejects_ambiguous_safety_counts_and_preserves_extern_fallback(self):
        safety = dict(ok=True, root_unsafe_blocks=0, root_uses_mem=0, extern=0,
                      ownership_errors=0, possible_leaks=0)
        raw = json.dumps(safety)
        with patch.object(run, "run", return_value=SimpleNamespace(stdout=raw)):
            self.assertEqual(run.check_app("qq", Path("app.qq"), None)["extern"], 0)
        with patch.object(run, "run", return_value=SimpleNamespace(stdout='{"extern":1,' + raw[1:])):
            with self.assertRaises(ValueError):
                run.check_app("qq", Path("app.qq"), None)


if __name__ == "__main__":
    unittest.main()
