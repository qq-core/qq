"""Check that HTTP replay binds the canonical release and application safety record."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from audit_spread import verify_qq_receipt
from build import HARNESS, digest, fingerprints
from apps.flagship import APPS
from apps.http.run import verify
from verify_receipts import COUNTERS


class QqReceiptTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.build = Path(temp.name)
        for name in ("qq", "qq.unstripped", "measure"):
            (self.build / name).write_bytes(name.encode())
        unstripped = self.build / "qq.unstripped"
        self.proof = dict(schema=1, compiler="0.8.21", target="native", release=True,
                          source_sha256="1" * 64, artifact_sha256=digest(unstripped),
                          artifact_bytes=unstripped.stat().st_size, bounds_proved=0, bounds_retained=1,
                          reachable_trust_count=2, reachable_extern_count=0, backend_verified=False,
                          **dict.fromkeys(COUNTERS, 0))
        self.row = dict(label="qq", binary_sha256=digest(self.build / "qq"), stripped_bytes=2,
                        build=["qq-alias", "build", "--release", "--receipt", "OUT/qq.json",
                               "-o", "OUT/qq", "http.qq"], files=fingerprints(["http.qq"]))
        self.safety = dict(root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, ownership_errors=0,
                           possible_leaks=0, disproved=0, reachable_trust_count=2, reachable_extern_count=0)
        self.manifest = dict(arms={"qq": self.row}, launcher_sha256=digest(self.build / "measure"),
                             harness=fingerprints(HARNESS),
                             tools={"qq": dict(version="qq 0.8.21", source_sha256="1" * 64, safety=self.safety)})
        self.save_receipt()

    def save_receipt(self, raw=None):
        path = self.build / "qq.json"
        path.write_text(json.dumps(self.proof) if raw is None else raw)
        self.row["receipt_sha256"] = digest(path)

    def test_exact_release_with_a_different_compiler_basename(self):
        verify(self.build, self.manifest)
        verify_qq_receipt(self.build, self.manifest)

    def test_new_helper_invalidates_single_file_release(self):
        with patch.dict(APPS, http=("http.qq", "helper.qq")):
            with self.assertRaisesRegex(ValueError, "qq build did not match"):
                verify(self.build, self.manifest)

    def test_live_run_checks_the_whole_standard_library(self):
        with patch("apps.flagship.ROOT", self.build):
            std = self.build / "std"
            std.mkdir()
            module = std / "http.qq"
            module.write_bytes(b"initial")
            self.manifest["tools"]["qq"]["std"] = {module.name: digest(module)}
            verify(self.build, self.manifest, live=True)
            (std / "new.qq").write_bytes(b"extra")
            with self.assertRaisesRegex(ValueError, "standard library changed"):
                verify(self.build, self.manifest, live=True)
            verify(self.build, self.manifest)

    def save_elf(self, machine, target="x86_64-linux"):
        unstripped = self.build / "qq.unstripped"
        image = bytearray(64)
        image[:7] = b"\x7fELF\x02\x01\x01"
        image[18:20] = machine.to_bytes(2, "little")
        unstripped.write_bytes(image)
        self.proof.update(target=target, artifact_bytes=len(image), artifact_sha256=digest(unstripped))
        self.save_receipt()

    def test_direct_receipt_replays_on_another_architecture(self):
        self.row["build_host"] = {"os": "Linux", "machine": "x86_64"}
        self.save_elf(62)
        with patch("platform.system", return_value="Linux"), patch("platform.machine", return_value="aarch64"):
            verify(self.build, self.manifest)
            verify_qq_receipt(self.build, self.manifest)
            with self.assertRaisesRegex(ValueError, "differs from the measurement host"):
                verify(self.build, self.manifest, live=True)

    def test_native_receipt_agrees_with_the_saved_host_and_executable(self):
        self.save_elf(62, target="native")
        self.row["build_host"] = {"os": "Linux", "machine": "x86_64"}
        with patch("platform.system", return_value="Linux"), patch("platform.machine", return_value="aarch64"):
            for check in (verify, verify_qq_receipt):
                check(self.build, self.manifest)
            self.row["build_host"]["machine"] = "aarch64"
            for check in (verify, verify_qq_receipt):
                with self.subTest(reader=check.__name__):
                    with self.assertRaisesRegex(ValueError, "wrong artifact format or CPU for aarch64-linux"):
                        check(self.build, self.manifest)

    def test_native_receipt_rejects_unsupported_recorded_hosts(self):
        self.save_elf(62, target="native")
        for system, machine in (("linux", "aarch64"), ("FakeOS", "FakeCPU"), ("Linux", "riscv64"),
                                ("Darwin", "x86_64"), ("Windows", "AMD64")):
            self.row["build_host"] = {"os": system, "machine": machine}
            for check in (verify, verify_qq_receipt):
                with self.subTest(system=system, machine=machine, reader=check.__name__):
                    with self.assertRaisesRegex(ValueError, "unsupported recorded native build host"):
                        check(self.build, self.manifest)

    def test_direct_receipt_agrees_with_the_saved_host_and_executable(self):
        cases = ((None, 62, "missing or invalid qq build host"),
                 ("aarch64", 62, "recorded Linux aarch64 host"),
                 ("x86_64", 183, "wrong artifact format or CPU"))
        for host, machine, error in cases:
            if host is not None:
                self.row["build_host"] = {"os": "Linux", "machine": host}
            self.save_elf(machine)
            for check in (verify, verify_qq_receipt):
                with self.subTest(host=host, machine=machine, reader=check.__name__):
                    with self.assertRaisesRegex(ValueError, error):
                        check(self.build, self.manifest)

    def test_an_explicit_backend_override_cannot_label_a_canonical_release(self):
        self.row["build"][3:3] = ["--target", "native"]
        for check in (verify, verify_qq_receipt):
            with self.subTest(reader=check.__name__), self.assertRaisesRegex(ValueError, "expected qq build --release"):
                check(self.build, self.manifest)

    def test_the_receipt_digest_does_not_replace_schema_and_artifact_verification(self):
        for changes, error in (({"schema": True}, "invalid receipt schema"),
                               ({"artifact_bytes": 1}, "receipt artifact size"),
                               ({"verified_instructions": 1}, "unverified receipt contains verifier counts")):
            with self.subTest(changes=changes):
                self.save_receipt(json.dumps(dict(self.proof, **changes)))
                with self.assertRaisesRegex(ValueError, error):
                    verify(self.build, self.manifest)
        self.save_receipt(json.dumps(self.proof)[:-1] + ', "schema": 1}')
        for check in (verify, verify_qq_receipt):
            with self.subTest(reader=check.__name__), self.assertRaisesRegex(ValueError, "duplicate"):
                check(self.build, self.manifest)

    def test_safety_counts_are_typed_and_agree_with_the_receipt(self):
        for field, value in (("root_unsafe_blocks", 1), ("root_uses_mem", False), ("root_extern", 1),
                             ("possible_leaks", 1), ("reachable_trust_count", 3)):
            with self.subTest(field=field):
                self.manifest["tools"]["qq"]["safety"] = dict(self.safety, **{field: value})
                with self.assertRaisesRegex(ValueError, "invalid qq safety counts"):
                    verify(self.build, self.manifest)


if __name__ == "__main__":
    unittest.main()
