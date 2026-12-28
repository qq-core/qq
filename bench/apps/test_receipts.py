"""Check a release receipt after moving a saved compiler and its artifacts."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps.flagship import ROOT, digest, verify_receipts


class ReceiptTest(unittest.TestCase):
    def test_replay_checks_relocated_compiler_by_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            checkout = work / "original-checkout"
            compiler = checkout / "bin/qq"
            new_compiler = work / "copied-compiler"
            new_compiler.write_bytes(b"prepared compiler")
            source = ROOT / "bench/apps/rg/search.qq"
            output = checkout / "original-work/bin/qq"
            release, stripped = work / "release", work / "stripped"
            release.write_bytes(b"release binary")
            stripped.write_bytes(b"stripped binary")
            receipt = dict(schema=1, compiler="0.1.0", target="native", release=True, backend_verified=False,
                           source_sha256="0" * 64, artifact_bytes=release.stat().st_size,
                           artifact_sha256=digest(release),
                           bounds_proved=3, bounds_retained=2, reachable_trust_count=1, reachable_extern_count=0,
                           verified_functions=0, verified_instructions=0, verified_branches=0,
                           verified_syscalls=0, verified_indirect_calls=0)
            (work / "receipt.json").write_text(json.dumps(receipt))
            program = dict(cwd=str(checkout), argv=[str(compiler), "build", "--release",
                           str(checkout / source.relative_to(ROOT)), "-o", str(output)],
                           built_sha256=digest(release), bytes=stripped.stat().st_size, sha256=digest(stripped))
            info = dict(programs={"qq": program}, qq_sha256=digest(new_compiler), receipt=receipt,
                        tools={"qq": "qq 0.1.0"})
            with patch.dict(os.environ, QQ_BIN=str(new_compiler)):
                verify_receipts(work, info, source)
                new_compiler.write_bytes(b"different compiler")
                with self.assertRaisesRegex(ValueError, "differs from the prepared build"):
                    verify_receipts(work, info, source)
            with patch.dict(os.environ, QQ_BIN=""):
                with self.assertRaisesRegex(ValueError, "Set QQ_BIN"):
                    verify_receipts(work, info, source)
                compiler.parent.mkdir(parents=True)
                compiler.write_bytes(b"prepared compiler")
                verify_receipts(work, info, source)


if __name__ == "__main__":
    unittest.main()
