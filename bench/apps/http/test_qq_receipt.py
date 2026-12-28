"""Check that HTTP replay binds the canonical release and application safety record."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from build import digest, fingerprints
from run import verify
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
        self.manifest = dict(arms={"qq": self.row}, launcher_sha256=digest(self.build / "measure"), harness={},
                             tools={"qq": dict(version="qq 0.8.21", source_sha256="1" * 64, safety=self.safety)})
        self.save_receipt()

    def save_receipt(self, raw=None):
        path = self.build / "qq.json"
        path.write_text(json.dumps(self.proof) if raw is None else raw)
        self.row["receipt_sha256"] = digest(path)

    def test_exact_release_with_a_different_compiler_basename(self):
        verify(self.build, self.manifest)

    def test_an_explicit_backend_override_cannot_label_a_canonical_release(self):
        self.row["build"][3:3] = ["--target", "native"]
        with self.assertRaisesRegex(ValueError, "expected qq build --release"):
            verify(self.build, self.manifest)

    def test_the_receipt_digest_does_not_replace_schema_and_artifact_verification(self):
        for changes, error in (({"schema": True}, "invalid receipt schema"),
                               ({"artifact_bytes": 1}, "receipt artifact size"),
                               ({"verified_instructions": 1}, "unverified receipt contains verifier counts")):
            with self.subTest(changes=changes):
                self.save_receipt(json.dumps(dict(self.proof, **changes)))
                with self.assertRaisesRegex(ValueError, error):
                    verify(self.build, self.manifest)
        self.save_receipt(json.dumps(self.proof)[:-1] + ', "schema": 1}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            verify(self.build, self.manifest)

    def test_safety_counts_are_typed_and_agree_with_the_receipt(self):
        for field, value in (("root_unsafe_blocks", 1), ("root_uses_mem", False), ("root_extern", 1),
                             ("possible_leaks", 1), ("reachable_trust_count", 3)):
            with self.subTest(field=field):
                self.manifest["tools"]["qq"]["safety"] = dict(self.safety, **{field: value})
                with self.assertRaisesRegex(ValueError, "invalid qq safety counts"):
                    verify(self.build, self.manifest)


if __name__ == "__main__":
    unittest.main()
