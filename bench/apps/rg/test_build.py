"""Check that the prepared ripgrep version belongs to the saved executable."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import build


class RipgrepBuildTest(TestCase):
    def test_version_follows_the_copy_when_path_changes_during_build(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            work = root / "work"
            work.mkdir()
            tool_dirs = [root / name for name in ("first", "second")]
            for index, directory in enumerate(tool_dirs):
                directory.mkdir()
                tool = directory / "rg"
                tool.write_text(f"#!/bin/sh\nprintf 'ripgrep fixture {index}\\n'\n")
                tool.chmod(0o700)
            lookup = root / "lookup"
            lookup.symlink_to(tool_dirs[1], target_is_directory=True)
            qq = root / "qq"
            qq.write_bytes(b"compiler fixture")
            real_run = build.run

            def run(args, **kwargs):
                if Path(args[0]).name == "rg":
                    return real_run(args, **kwargs)
                if args[0] == "clang" and args[-2] == "-o":
                    args[-1].write_bytes(b"launcher fixture")
                return SimpleNamespace(stdout="tool fixture")

            def build_qq(*args):
                os.environ["PATH"] = str(lookup)
                (work / "bin").mkdir()
                return {"qq": {}}, {}, {}

            with (patch.dict(os.environ, PATH=str(tool_dirs[0])), patch.object(build, "run", side_effect=run),
                  patch.object(build, "require_tools"), patch.object(build, "source_revision", return_value="fixture"),
                  patch.object(build, "source_sizes", return_value={}),
                  patch.object(build, "build_qq", side_effect=build_qq)):
                info = build.build(work, qq, None, vs_rg=True)
            installed = work / "bin/rg"
            expected = real_run([installed, "--version"], cwd=work).stdout.strip()
            self.assertEqual(info["programs"]["rg"]["path"], str(tool_dirs[1] / "rg"))
            self.assertEqual(info["programs"]["rg"]["sha256"], build.digest(installed))
            self.assertEqual(info["tools"]["rg"], expected)
