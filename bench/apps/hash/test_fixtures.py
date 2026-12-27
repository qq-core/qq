"""Check the reference manifest on raw file paths."""
import os
import tempfile
import unittest
from pathlib import Path

from fixtures import reference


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
