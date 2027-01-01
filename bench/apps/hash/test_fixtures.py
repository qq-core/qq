"""Check the reference manifest on raw file paths."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

import run
import test_report
from fixtures import EXPECTED, prepare, reference


class HashCheckTest(unittest.TestCase):
    def test_linked_tree_preserves_metadata_but_changes_the_command_path(self):
        case = test_report.ReportTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        run.measure(case.args)
        work = case.args.work
        tree = work / "tree"
        saved = tree.rename(work / "saved")
        tree.symlink_to(saved.name)
        with patch.object(run, "vmhwm", side_effect=AssertionError("warmup started")):
            for action in (run.measure, run.report):
                with self.subTest(action=action.__name__), self.assertRaisesRegex(ValueError, "real directory"):
                    action(case.args)
        with self.assertRaisesRegex(ValueError, "real directory"):
            prepare(work, ("edge",))
        self.assertFalse((saved / "edge").exists())

    def test_prepared_counts_match_regular_files_before_warmup(self):
        case = test_report.ReportTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        fixture = case.info["fixtures"]["small"]
        for key in ("files", "input_bytes", "manifest_bytes"):
            for value in (fixture[key] + 1, float(fixture[key])):
                with self.subTest(key=key, value=value), patch.dict(fixture, {key: value}):
                    case.meta.write_text(json.dumps(case.info))
                    with (patch.object(run, "run_binary", side_effect=AssertionError("warmup started")),
                          self.assertRaisesRegex(ValueError, "prepared ")):
                        run.measure(case.args)

    def test_saved_metadata_must_match_even_with_a_fresh_receipt(self):
        case = test_report.ReportTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.info.update(base=None)
        case.meta.write_text(json.dumps(case.info))
        run.measure(case.args)
        run.report(case.args)
        original = case.result.read_bytes()
        for key in ("input_bytes", "base", "ns", "minor_faults", "rss_kib", "vmhwm_kib"):
            data = json.loads(original)
            if key == "input_bytes":
                data[key] = float(data[key])
            elif key == "base":
                del data[key]
            elif key == "vmhwm_kib":
                data[key]["qq"]["--durable"] = 1
            else:
                data["samples"][0][key] = 1 if key == "rss_kib" else 1 << 63
            run.hash_report.write_report(case.args.work, data)
            with self.subTest(key=key), self.assertRaises(ValueError):
                run.report(case.args)

        data = json.loads(original)
        sample = data["samples"][-1]
        peak = data["vmhwm_kib"][sample["binary"]][sample["mode"]]
        for replacement, reason in ((None, "invalid timing sample"), (dict(sample, vmhwm_kib=None), "VmHWM"),
                                    (dict(sample, vmhwm_kib=peak), "VmHWM")):
            data["samples"][-1] = replacement
            run.hash_report.write_report(case.args.work, data)
            with self.subTest(sample=replacement), self.assertRaisesRegex(ValueError, reason):
                run.report(case.args)

    def test_full_archive_checks_the_regular_file_manifest_in_its_own_tree(self):
        def extract(tree, archive, ignore_files):
            self.assertEqual((archive, ignore_files), (source, "linux-all"))
            root = tree / "linux"
            (root / ".git").mkdir(parents=True)
            (root / ".config").write_bytes(b"name")
            (root / "binary").write_bytes(b"\0raw")

        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "linux-6.12.tar.xz"
            with patch("apps.rg.fixtures.extract", side_effect=extract):
                # A regular-only projection cannot stand in for the older filtered one.
                with patch.dict(EXPECTED, {"linux-all": {"files": 2, "input_bytes": 8}}):
                    info = prepare(work, (), linux_all_archive=source)
                    run.verified_reference(work, {"fixtures": info}, "linux-all")
            self.assertFalse((work / "tree/linux").exists())
            self.assertEqual(list(info), ["linux-all"])
            self.assertEqual((work / "reference/linux-all.manifest").read_bytes(),
                             reference(work / "tree/linux-all")[0])
            with self.assertRaisesRegex(ValueError, "Linux 6.12"):
                run.prepared_fixture({"linux": info["linux-all"]}, "linux")

    def test_rejects_consistent_substitute_trees(self):
        for variant in run.VARIANTS:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                root = work / "tree" / variant
                root.mkdir(parents=True)
                (root / "file").write_bytes(b"other input")
                manifest, _, _ = reference(root)
                expected = work / "reference" / f"{variant}.manifest"
                expected.parent.mkdir()
                expected.write_bytes(manifest)
                alternate = dict(run.hash_report.tree_metadata(root), manifest_bytes=len(manifest),
                                 manifest_sha256=run.digest(expected))
                with self.assertRaisesRegex(ValueError, "Linux 6.12" if variant.startswith("linux") else "fixture"):
                    run.verified_reference(work, {"fixtures": {variant: alternate}}, variant)

    def test_rejects_equal_length_substitution_with_the_saved_manifest(self):
        case = test_report.ReportTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.entry.write_bytes(b"y")
        case.info["fixtures"]["small"]["tree_sha256"] = run.tree_fingerprint(case.entry.parent)
        with self.assertRaisesRegex(ValueError, "input tree changed"):
            run.verified_reference(case.args.work, case.info, "small")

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

    def test_invalid_mode_requires_clean_exit_and_original_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            binary, dst = work / "bin/qq", work / "manifest"
            dst.touch(mode=0o600)

            def replace(*args, **kwargs):
                copy = dst.with_suffix(".tmp")
                copy.write_bytes(dst.read_bytes())
                copy.chmod(0o600)
                copy.replace(dst)
                return SimpleNamespace(returncode=2)

            with patch.object(run.subprocess, "run", return_value=SimpleNamespace(returncode=2)):
                run.check_bad_modes(work, binary, dst)
            for fault in (replace, lambda *a, **kw: SimpleNamespace(returncode=-6)):
                with (patch.object(run.subprocess, "run", side_effect=fault),
                      self.assertRaisesRegex(AssertionError, "invalid mode")):
                    run.check_bad_modes(work, binary, dst)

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
    def test_reference_rejects_invalid_roots_but_accepts_empty_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            empty.mkdir()
            (root / "alias").symlink_to(empty.name)
            (root / "file").touch()
            self.assertEqual(reference(empty)[1:], (0, 0))
            for name in ("missing", "alias", "file"):
                with self.subTest(name=name), self.assertRaises((OSError, ValueError)):
                    reference(root / name)

    def test_unreadable_subtree_cannot_produce_a_partial_manifest_or_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "nested"
            nested.mkdir()
            (nested / "data").write_bytes(b"omitted")
            (root / "visible").touch()
            scan = os.scandir

            def denied(path):
                if Path(path) == nested:
                    raise PermissionError(path)
                return scan(path)

            with patch("os.scandir", denied):
                for read in (reference, run.hash_report.tree_metadata):
                    with self.subTest(read=read.__name__), self.assertRaises(PermissionError):
                        read(root)

    def test_source_snapshot_requires_standard_library_listing(self):
        with patch("os.scandir", side_effect=PermissionError), self.assertRaises(PermissionError):
            run.source_snapshot()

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
