"""Check the receipt from a prepared canonical release."""

import json
from pathlib import Path
from shlex import join
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hash_build import qq_command, verify_qq_build
from hash_report import digest


def elf_header(machine):
    return b"\x7fELF\x02\x01\x01" + bytes(11) + machine.to_bytes(2, "little") + bytes(44)


class HashReleaseReceiptTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.binary = self.work / "bin/qq"
        self.binary.parent.mkdir()
        self.proof = dict(schema=1, compiler="0.1.0", release=True, backend_verified=False,
                          source_sha256="a" * 64, bounds_proved=1, bounds_retained=2,
                          reachable_trust_count=3, reachable_extern_count=0,
                          verified_functions=0, verified_instructions=0, verified_branches=0,
                          verified_syscalls=0, verified_indirect_calls=0)
        command = join(qq_command("$QQ_BIN", Path("$REPO"), Path("$WORK")))
        self.program = {"command": command}
        safety = dict(root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, ownership_errors=0,
                      possible_leaks=0, disproved=0, reachable_trust_count=3, reachable_extern_count=0)
        self.host = dict(os="Linux", machine="x86_64")
        self.info = dict(binaries={"qq": self.program}, qq_compiler={"version": "qq 0.1.0"},
                         host=self.host, qq_safety=safety)

    def save(self, target, image, **updates):
        self.binary.write_bytes(image)
        expected = digest(self.binary)
        proof = dict(self.proof, target=target, artifact_bytes=len(image), artifact_sha256=expected)
        path = self.work / "qq.json"
        path.write_text(json.dumps(proof | updates))
        self.program.update(sha256=expected, bytes=len(image), receipt_sha256=digest(path))

    def test_native_and_direct_release_receipts(self):
        cases = (("AMD64", "native", elf_header(62)), ("arm64", "native", elf_header(183)),
                 ("x86_64", "x86_64-linux", elf_header(62)), ("aarch64", "aarch64-linux", elf_header(183)))
        with patch("platform.system", return_value="Darwin"), patch("platform.machine", return_value="arm64"):
            for machine, target, image in cases:
                with self.subTest(target=target):
                    self.host["machine"] = machine
                    self.save(target, image)
                    verify_qq_build(self.work, self.info)

    def test_native_receipt_rejects_unsupported_recorded_hosts(self):
        self.save("native", b"not an executable")
        for system, machine in (("Linux", "riscv64"), ("Windows", "AMD64")):
            self.host.update(os=system, machine=machine)
            with self.subTest(system=system, machine=machine):
                with self.assertRaisesRegex(ValueError, "unsupported recorded native build host"):
                    verify_qq_build(self.work, self.info)

    def test_rechecks_actual_image_and_build_receipt(self):
        elf = elf_header(62)
        self.save("x86_64-linux", elf, backend_verified=True, verified_functions=1, verified_instructions=2)
        with self.assertRaisesRegex(ValueError, "verification flag"):
            verify_qq_build(self.work, self.info)
        self.save("x86_64-linux", elf_header(183))
        with self.assertRaisesRegex(ValueError, "wrong artifact format or CPU"):
            verify_qq_build(self.work, self.info)
        self.save("x86_64-linux", elf)
        self.binary.write_bytes(elf[:-1] + b"\x01")
        with self.assertRaisesRegex(ValueError, "artifact digest"):
            verify_qq_build(self.work, self.info)
        self.binary.write_bytes(elf)
        self.host["machine"] = "arm64"
        with self.assertRaisesRegex(ValueError, "recorded Linux arm64 host"):
            verify_qq_build(self.work, self.info)


if __name__ == "__main__":
    unittest.main()
