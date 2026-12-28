"""Check the release and safety records from a prepared comparison."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps.flagship import ROOT, digest, verify_prepared_qq


class ReceiptTest(unittest.TestCase):
    @contextmanager
    def prepared(self):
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
            safety = dict(ok=True, root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, extern=0,
                          ownership_errors=0, possible_leaks=0, disproved=0,
                          reachable_trust_count=1, reachable_extern_count=0)
            info = dict(programs={"qq": program}, qq_sha256=digest(new_compiler), receipt=receipt,
                        safety=safety, tools={"qq": "qq 0.1.0"})
            yield work, info, source, compiler, new_compiler

    def test_replay_checks_relocated_compiler_by_digest(self):
        with self.prepared() as (work, info, source, compiler, new_compiler):
            with patch.dict(os.environ, QQ_BIN=str(new_compiler)):
                verify_prepared_qq(work, info, source)
                new_compiler.write_bytes(b"different compiler")
                with self.assertRaisesRegex(ValueError, "differs from the prepared build"):
                    verify_prepared_qq(work, info, source)
            with patch.dict(os.environ, QQ_BIN=""):
                with self.assertRaisesRegex(ValueError, "Set QQ_BIN"):
                    verify_prepared_qq(work, info, source)
                compiler.parent.mkdir(parents=True)
                compiler.write_bytes(b"prepared compiler")
                verify_prepared_qq(work, info, source)

    def test_direct_default_checks_the_artifact_and_host(self):
        with (self.prepared() as (work, info, source, _, compiler), patch.dict(os.environ, QQ_BIN=str(compiler)),
              patch("platform.system", return_value="Linux")):
            image = bytearray(64)
            image[:7] = b"\x7fELF\x02\x01\x01"
            cases = (("x86_64", "x86_64-linux", 62, 183, "aarch64"),
                     ("aarch64", "aarch64-linux", 183, 62, "x86_64"),
                     ("arm64", "aarch64-linux", 183, 62, "x86_64"))
            binary = work / "release"
            for host, target, expected, other, foreign in cases:
                for machine in (expected, other):
                    with self.subTest(host=host, elf_machine=machine), patch("platform.machine", return_value=host):
                        image[18:20] = machine.to_bytes(2, "little")
                        binary.write_bytes(image)
                        info["receipt"].update(target=target, artifact_bytes=len(image),
                                               artifact_sha256=digest(binary))
                        info["programs"]["qq"]["built_sha256"] = digest(binary)
                        (work / "receipt.json").write_text(json.dumps(info["receipt"]))
                        if machine == expected:
                            verify_prepared_qq(work, info, source)
                            with (patch("platform.machine", return_value=foreign),
                                  self.assertRaisesRegex(ValueError, "does not match this host")):
                                verify_prepared_qq(work, info, source)
                        else:
                            with self.assertRaisesRegex(ValueError, "wrong artifact format or CPU"):
                                verify_prepared_qq(work, info, source)

    def test_replay_requires_exact_saved_safety_counts(self):
        with self.prepared() as (work, info, source, _, compiler), patch.dict(os.environ, QQ_BIN=str(compiler)):
            verify_prepared_qq(work, info, source)
            for key, value in (
                ("ok", 1), ("root_unsafe_blocks", 1), ("root_uses_mem", 1), ("root_extern", False),
                ("ownership_errors", 0.0), ("possible_leaks", 1), ("disproved", 1), ("extern", 1),
                ("reachable_trust_count", 2), ("reachable_trust_count", True), ("reachable_extern_count", 1),
            ):
                changed = dict(info, safety=dict(info["safety"], **{key: value}))
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, f"qq safety.*{key}"):
                    verify_prepared_qq(work, changed, source)
            del info["safety"]
            with self.assertRaisesRegex(ValueError, "qq safety record"):
                verify_prepared_qq(work, info, source)


if __name__ == "__main__":
    unittest.main()
