"""Check that pinned mount identity includes filesystem options."""
import io
import os
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps import flagship


@skipUnless(sys.platform == "linux", "requires Linux file descriptors")
class MountIdentityTest(TestCase):
    def observation(self, path, super_options):
        def record(name, mode):
            self.assertEqual(mode, "rb")
            if name == "/proc/self/mountinfo":
                return io.BytesIO(
                    b"410 30 8:2 / /other rw - ext4 /dev/other rw\n"
                    b"41 30 8:1 /with\\040space /fixture rw,relatime shared:2 - ext4 /dev/fixture "
                    + super_options + b"\n"
                )
            self.assertTrue(name.startswith("/proc/self/fdinfo/"), name)
            fd = int(name.rsplit("/", 1)[1])
            self.assertTrue(os.path.samestat(os.fstat(fd), path.stat()))
            return io.BytesIO(b"pos:\t0\nflags:\t010000000\nmnt_id:\t41\n")

        with patch("builtins.open", side_effect=record):
            return flagship.mount_identity(path)

    def test_filesystem_option_change_on_the_same_mount(self):
        ordered = b"rw,data=ordered"
        writeback = b"rw,data=writeback"
        with TemporaryDirectory() as folder:
            root = Path(folder)
            before = self.observation(root, ordered)
            after = self.observation(root, writeback)
        shared = dict(mount_id=41, device="8:1", filesystem="ext4", vfs_options=["rw", "relatime"])
        self.assertEqual(before, dict(shared, super_options_sha256=sha256(ordered).hexdigest()))
        self.assertEqual(after, dict(shared, super_options_sha256=sha256(writeback).hexdigest()))
