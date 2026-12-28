"""Check the reference manifest on raw file paths."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

import run
from fixtures import reference



class HashCheckTest(unittest.TestCase):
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
