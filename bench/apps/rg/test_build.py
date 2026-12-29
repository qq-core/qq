"""Check the saved search executables and the version of the installed ripgrep."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import build


def program(work, name, data):
    exe = work / "bin" / name
    exe.write_bytes(data)
    return dict(source=name, sha256=build.digest(exe), bytes=len(data))


class RipgrepBuildTest(TestCase):
    def test_distinct_labels_and_matching_digests_can_describe_one_executable(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "bin").mkdir()
            programs = {name: program(work, name, b"same search") for name in ("c", "go")}
            with self.assertRaisesRegex(ValueError, "c and go use the same executable"):
                build.verify_executables(work, programs)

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
                return {"qq": program(work, "qq", b"qq search")}, {}, {}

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
            row = info["programs"]["rg"]
            for change in (dict(source="qq"), dict(bytes=row["bytes"] + 1), dict(bytes=float(row["bytes"]))):
                with self.subTest(change=change), patch.dict(row, change), self.assertRaisesRegex(ValueError, "for rg"):
                    build.verify_executables(work, info["programs"])
