"""Check that a Zed rebuild publishes only the current bundle."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from build import publish_bundle


class BundlePublication(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fresh = self.root / "fresh"
        self.out = self.root / "installed" / "qq"
        (self.fresh / "grammars").mkdir(parents=True)
        (self.fresh / "languages/qq").mkdir(parents=True)
        (self.fresh / "extension.toml").write_bytes(b'id = "qq"\n')
        (self.fresh / "extension.wasm").write_bytes(b"extension")
        (self.fresh / "grammars/qq.wasm").write_bytes(b"parser")
        (self.fresh / "languages/qq/highlights.scm").write_bytes(b"(identifier) @variable\n")

    def files(self, root):
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def test_rebuild_excludes_removed_queries(self):
        self.assertIsNone(publish_bundle(self.fresh, self.out))
        stale = Path("languages/qq/folds.scm")
        (self.out / stale).write_bytes(b"(block) @fold\n")
        (self.fresh / "extension.wasm").write_bytes(b"new extension")
        backup = publish_bundle(self.fresh, self.out)
        self.assertEqual(self.files(self.fresh), self.files(self.out))
        self.assertEqual((backup / stale).read_bytes(), b"(block) @fold\n")
        self.assertEqual((backup / "extension.wasm").read_bytes(), b"extension")
        self.assertIsNone(publish_bundle(self.fresh, self.out))
        installed = self.out.resolve()
        self.assertEqual(set(installed.parent.iterdir()), {installed, backup.parent})

    def test_failed_install_restores_previous_bundle(self):
        publish_bundle(self.fresh, self.out)
        (self.fresh / "extension.wasm").write_bytes(b"new extension")
        rename = Path.rename

        def fail_new(path, target):
            if path.name == "new":
                raise OSError("could not install the new bundle")
            return rename(path, target)

        with patch.object(Path, "rename", fail_new), self.assertRaisesRegex(OSError, "could not install"):
            publish_bundle(self.fresh, self.out)
        self.assertEqual((self.out / "extension.wasm").read_bytes(), b"extension")
        self.assertEqual(set(self.out.parent.iterdir()), {self.out})

    def test_foreign_directory_stays_unchanged(self):
        self.out.mkdir(parents=True)
        (self.out / "keep").write_bytes(b"unrelated file")
        with self.assertRaisesRegex(ValueError, "not a generated qq directory"):
            publish_bundle(self.fresh, self.out)
        self.assertEqual(self.files(self.out), {Path("keep"): b"unrelated file"})


if __name__ == "__main__":
    main()
