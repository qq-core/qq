"""Check flagship application limits and standard library inputs."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps import flagship

SAFETY = (
    '{"ok":true,"root_unsafe_blocks":0,"root_uses_mem":0,"root_extern":0,'
    '"ownership_errors":0,"possible_leaks":0,"disproved":0}'
)


class SourceLimitsTest(TestCase):
    def test_accepts_limits_and_rejects_wide_secondary_module(self):
        with TemporaryDirectory() as tmp:
            rg = Path(tmp) / "rg"
            rg.mkdir()
            search, ignore = rg / "search.qq", rg / "ignore.qq"
            search.write_text("// example\n" * 500)
            limit = "// " + "a" * 117
            ignore.write_text(limit + "\n")
            with patch.object(flagship, "run", return_value=SimpleNamespace(stdout=SAFETY)) as run:
                flagship.check_qq(Path("qq"), search)
                run.reset_mock()
                ignore.write_text(limit + "b\n")
                with self.assertRaisesRegex(ValueError, "ignore.qq line 1 has 121 columns"):
                    flagship.check_qq(Path("qq"), search)
                run.assert_not_called()

    def test_rejects_overlong_primary_module(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "gzip.qq"
            source.write_text("// example\n" * 501)
            with patch.object(flagship, "run", return_value=SimpleNamespace(stdout=SAFETY)) as run:
                with self.assertRaisesRegex(ValueError, "gzip.qq has 501 lines"):
                    flagship.check_qq(Path("qq"), source)
                run.assert_not_called()

    def test_snapshot_requires_a_standard_library_listing(self):
        with TemporaryDirectory() as tmp, patch.object(flagship, "ROOT", Path(tmp)):
            with self.assertRaises(FileNotFoundError):
                flagship.source_snapshot(flagship.HERE / "rg", [], [], {})
            (Path(tmp) / "std").mkdir()
            with self.assertRaisesRegex(ValueError, "No standard library sources"):
                flagship.source_snapshot(flagship.HERE / "rg", [], [], {})
