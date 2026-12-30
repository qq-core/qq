"""Check the reference manifest on raw file paths."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

import run
import test_report
from fixtures import reference


class HashCheckTest(unittest.TestCase):
    def test_linux_rejects_a_consistent_substitute_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            root = work / "tree/linux"
            root.mkdir(parents=True)
            (root / "file").write_bytes(b"other input")
            manifest, size, count = reference(root)
            expected = work / "reference/linux.manifest"
            expected.parent.mkdir()
            expected.write_bytes(manifest)
            alternate = dict(files=count, input_bytes=size, manifest_bytes=len(manifest),
                             manifest_sha256=run.digest(expected), tree_sha256=run.tree_fingerprint(root))
            with self.assertRaisesRegex(ValueError, "Linux 6.12"):
                run.verified_reference(work, {"fixtures": {"linux": alternate}}, "linux")

    def test_rejects_reused_manifest_before_seeding_the_next_launch(self):
        case = test_report.ReportTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        reference = case.args.work / "reference/small.manifest"
        reference.chmod(0o600)
        for launch, error in ((1, "warmup failed"), (run.BLOCK + 1, "incorrect manifest")):
            for linked in (False, True):
                with self.subTest(launch=launch, linked=linked):
                    def publish(dst):
                        if writes.call_count < launch:
                            normal(dst)
                        elif linked:
                            dst.unlink()
                            dst.hardlink_to(reference)
                        else:
                            dst.write_bytes(b"manifest")
                            dst.chmod(0o600)

                    normal = case.publish
                    with patch.object(case, "publish", side_effect=publish) as writes:
                        with self.assertRaisesRegex(AssertionError, error):
                            run.measure(case.args)
                        self.assertEqual(writes.call_count, launch)
                    self.assertEqual(reference.read_bytes(), b"manifest")
                    self.assertFalse(case.result.exists())
                    self.assertFalse(case.receipt.exists())

    def test_release_build_paths_use_physical_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            physical, link = root / "physical", root / "linked"
            physical.mkdir()
            link.symlink_to(physical, target_is_directory=True)
            args = SimpleNamespace(qq=Path("qq"), safety_cfg_cutover=False)
            with (patch.object(tempfile, "tempdir", str(link)), patch.object(run, "check_qq"),
                  patch.object(run, "execute") as execute, patch.object(run, "check_release") as check):
                run.check(args)
            child = execute.call_args.kwargs["env"]
            work = Path(child["TMPDIR"])
            self.assertEqual(work.parent, physical)
            self.assertEqual(child["QQ_CACHE"], str(work / "cache"))
            self.assertEqual(execute.call_args.args[0][-4:], ["--receipt", str(work / "qq.json"),
                                                            "-o", str(work / "bin/qq")])
            check.assert_called_once_with(work, work / "bin/qq", run.MODES)


class ReferenceTest(unittest.TestCase):
    def test_reference_raw_paths(self):
        files = ((b"\x80/leaf", b"x"), (b"\xc3\xa9", b"yz"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in reversed(files):
                path = root / os.fsdecode(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            manifest, total, count = reference(root)
        self.assertEqual((total, count), (3, 2))
        offset = 12
        for name, data in files:
            length = int.from_bytes(manifest[offset:offset + 4], "little")
            offset += 4
            self.assertEqual(manifest[offset:offset + length], name)
            offset += length
            self.assertEqual(int.from_bytes(manifest[offset:offset + 8], "little"), len(data))
            offset += 44
        self.assertEqual(len(manifest) - offset, 32)
