"""Check that a reused server stays bound to its source and build receipts."""

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import audit_spread
import build
from build import (LABEL, REFERENCE_MANIFEST, copy_reference, digest, fingerprints,
                   go_toolchain, inputs, prepare, read_references)
from apps.http.run import verify


class ReferenceBuildTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name)
        self.original = self.path / "build.json"
        self.binary = self.path / "nethttp"
        self.initial_binary = b"reference executable"
        self.binary.write_bytes(self.initial_binary)
        files = fingerprints(sum(inputs("nethttp"), []))
        self.manifest = dict(base_commit="a" * 40, build_cpus=[0, 1],
                             tools={"go": {"version": "go"}, "strip": {"version": "strip"}},
                             arms={"nethttp": dict(label=LABEL["nethttp"], files=files,
                                                   stripped_bytes=len(self.initial_binary),
                                                   binary_sha256=digest(self.binary))})

    def save_manifest(self):
        self.original.write_text(json.dumps(self.manifest))

    def test_go_build_ignores_local_flags_and_workspace(self):
        overrides = {"GOFLAGS": "-gcflags=all=-N", "GOENV": str(self.path / "goenv"),
                     "GOWORK": str(self.path / "go.work"), "GOTOOLCHAIN": "go1.22.2", "GOOS": "windows",
                     "GOARCH": "386", "GOAMD64": "v3", "GOARM64": "v9.0", "GOEXPERIMENT": "none"}
        expected = {"GOFLAGS": "", "GOENV": "off", "GOWORK": "off", "GOTOOLCHAIN": "local",
                    "GOOS": "", "GOARCH": "", "GOAMD64": "", "GOARM64": "", "GOEXPERIMENT": ""}
        driver = self.path / "toolchain/bin/go"
        for name in ("nethttp", "fasthttp"):
            with self.subTest(name=name), patch.dict(os.environ, overrides):
                _, argv, child, settings = prepare(self.path, name, None, [0, 1], None, {}, go=driver)
                self.assertEqual(argv[0], str(driver))
                self.assertEqual(child["GOROOT"], str(driver.parent.parent))
                self.assertEqual({key: child.get(key) for key in expected}, expected)
                self.assertEqual(settings["go_environment"], expected)
                self.assertEqual("-tags" in argv, name == "fasthttp")
                if name == "fasthttp":
                    self.assertEqual(argv[argv.index("-tags") + 1], name)

    def test_records_selected_go_toolchain_instead_of_its_launcher(self):
        root = self.path.resolve() / "toolchain"
        driver = root / "bin/go"
        driver.parent.mkdir(parents=True)
        driver.write_bytes(b"the selected Go executable")
        alias = self.path / "toolchain alias"
        alias.symlink_to(root, target_is_directory=True)
        version = "go version go1.27.5 linux/amd64"
        choice = dict(GOROOT=str(alias), GOVERSION="go1.27.5")
        with patch("build.sp.check_output", side_effect=[json.dumps(choice), version]) as run_go:
            self.assertEqual(go_toolchain(self.path), (driver, dict(version=version, sha256=digest(driver))))
        launcher, selected = run_go.call_args_list
        self.assertEqual(launcher.args[0], ["go", "env", "-json", "GOROOT", "GOVERSION"])
        self.assertEqual(selected.args[0], [driver, "version"])
        self.assertEqual(selected.kwargs["env"]["GOTOOLCHAIN"], "local")
        self.assertEqual(selected.kwargs["env"]["GOROOT"], str(driver.parent.parent))
        devel = "devel go1.28-ffb3e574 Thu Aug 29 20:16:26 2024 +0000"
        devel_choice = dict(choice, GOVERSION=devel)
        devel_version = f"go version {devel} linux/amd64"
        with patch("build.sp.check_output", side_effect=[json.dumps(devel_choice), devel_version]):
            self.assertEqual(go_toolchain(self.path), (driver, dict(version=devel_version, sha256=digest(driver))))
        with patch("build.sp.check_output", side_effect=[json.dumps(dict(choice, GOVERSION="go1.27.4")), version]):
            with self.assertRaisesRegex(ValueError, "Go toolchain version changed"):
                go_toolchain(self.path)

    def test_archive_without_git_metadata_keeps_exact_input_receipts(self):
        self.save_manifest()
        archive = self.path / "unpacked"
        archive.mkdir()
        out = self.path / "built"
        argv = ["build.py", str(out), "--arms", "nethttp", "--cpus", "0",
                "--reuse-references", str(self.path)]

        def launcher(cmd, *, check):
            self.assertTrue(check)
            self.assertEqual(cmd[0], "clang")
            cmd[-1].write_bytes(b"launcher")

        with (patch.object(build, "ROOT", archive), patch("apps.flagship.ROOT", archive),
              patch.object(sys, "argv", argv), patch.dict(os.environ, {}, clear=True),
              patch("build.os.sched_getaffinity", return_value={0}),
              patch("build.tool", return_value={}),
              patch.object(build, "sp", SimpleNamespace(run=launcher, check_output=build.sp.check_output)),
              patch("build.token_counts", return_value={"go/usage.go": 8, "go/http.go": 7, "check.py": 6})):
            build.main()
        manifest = json.loads((out / "build.json").read_bytes())
        self.assertIsNone(manifest["base_commit"])
        self.assertEqual(manifest["arms"]["nethttp"]["reference_build"]["base_commit"], "a" * 40)
        verify(out, manifest)

    def test_rejects_changed_dependency_lock_and_executable(self):
        files = self.manifest["arms"]["nethttp"]["files"]
        expected = files["go/go.sum"]
        files["go/go.sum"] = "0" * 64
        self.save_manifest()
        with self.assertRaisesRegex(ValueError, "reference sources do not match"):
            read_references(self.path, ["nethttp"])
        files["go/go.sum"] = expected
        self.save_manifest()
        self.binary.write_bytes(b"!" + self.initial_binary[1:])
        with self.assertRaisesRegex(ValueError, "reference executable changed"):
            read_references(self.path, ["nethttp"])

    def test_same_executable_with_distinct_sources_and_labels(self):
        arms = self.manifest["arms"]
        arms["fasthttp"] = dict(arms["nethttp"], label=LABEL["fasthttp"],
                                files=fingerprints(sum(inputs("fasthttp"), [])))
        (self.path / "fasthttp").write_bytes(self.initial_binary)
        launcher = self.path / "measure"
        launcher.write_bytes(b"launcher")
        self.manifest.update(harness=fingerprints(build.HARNESS), launcher_sha256=digest(launcher))
        self.save_manifest()
        with self.assertRaisesRegex(ValueError, "duplicate server executable"):
            read_references(self.path, list(arms))
        for live in (True, False):
            with self.subTest(live=live), self.assertRaisesRegex(ValueError, "duplicate server executable"):
                verify(self.path, self.manifest, live=live)
        with self.assertRaisesRegex(ValueError, "duplicate server executable"):
            audit_spread.verify_reference_receipts(self.path, arms)

    def test_partial_inputs_cannot_verify_the_same_server(self):
        launcher = self.path / "measure"
        launcher.write_bytes(b"launcher")
        files = self.manifest["arms"]["nethttp"]["files"]
        harness = fingerprints(build.HARNESS)
        self.manifest.update(harness=harness, launcher_sha256=digest(launcher))
        verify(self.path, self.manifest)
        audit_spread.verify_sources(self.manifest)
        for group in (harness, files):
            for path in list(group):
                with self.subTest(path=path):
                    value = group.pop(path)
                    with self.assertRaises(ValueError):
                        verify(self.path, self.manifest)
                    with self.assertRaises(ValueError):
                        audit_spread.verify_sources(self.manifest)
                    group[path] = value

    def test_reference_size_matches_the_server_on_disk(self):
        launcher = self.path / "measure"
        launcher.write_bytes(b"launcher")
        self.manifest.update(harness=fingerprints(build.HARNESS), launcher_sha256=digest(launcher))
        arms = self.manifest["arms"]
        size = self.binary.stat().st_size
        for value in (size + 1, float(size)):
            arms["nethttp"]["stripped_bytes"] = value
            self.save_manifest()
            with self.subTest(donor=value), self.assertRaises(ValueError):
                read_references(self.path, ["nethttp"])
            for live in (True, False):
                with self.subTest(size=value, live=live), self.assertRaises(ValueError):
                    verify(self.path, self.manifest, live=live)
            with self.subTest(audit=value), self.assertRaises(ValueError):
                audit_spread.verify_reference_receipts(self.path, arms)

    def test_reference_rejects_ambiguous_executable_metadata(self):
        data = json.dumps(self.manifest).replace('"stripped_bytes":', '"stripped_bytes": 0, "stripped_bytes":')
        self.original.write_text(data)
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            read_references(self.path, ["nethttp"])
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            audit_spread.read(self.original)

    def test_rejects_dangling_reference_manifest(self):
        self.save_manifest()
        (self.path / REFERENCE_MANIFEST).symlink_to(self.path / "missing.json")
        with self.assertRaisesRegex(ValueError, "reference build manifest must be a regular file"):
            read_references(self.path, ["nethttp"])

    def test_reuse_keeps_origin_and_rejects_missing_or_changed_manifest(self):
        self.manifest["cohort_builds"] = {"nethttp": {"sha256": "1" * 64, "build_cpus": [7], "base_commit": "b" * 40}}
        self.save_manifest()
        rows, raw = read_references(self.path, ["nethttp"])
        out = self.path / "combined"
        out.mkdir()
        row = copy_reference(self.path, out, "nethttp", rows["nethttp"],
                             {"go/usage.go": 8, "go/http.go": 7, "check.py": 6})
        self.assertEqual(row["reference_build"]["origin_manifest_sha256"], "1" * 64)
        self.assertEqual(row["reference_build"]["build_cpus"], [7])
        launcher = out / "measure"
        launcher.write_bytes(b"launcher")
        manifest = dict(self.manifest, harness=fingerprints(build.HARNESS),
                        launcher_sha256=digest(launcher), arms={"nethttp": row})
        retained = out / REFERENCE_MANIFEST
        with self.assertRaisesRegex(ValueError, "reference build manifest is missing"):
            verify(out, manifest)
        retained.write_bytes(raw)
        verify(out, manifest)
        (out / "build.json").write_text(json.dumps(manifest))
        replayed, _ = read_references(out, ["nethttp"])
        lineage = replayed["nethttp"]["reference_build"]
        self.assertEqual(lineage["origin_manifest_sha256"], "1" * 64)
        self.assertEqual(lineage["manifest_sha256"], digest(out / "build.json"))
        wrong_origin = {**row["reference_build"], "base_commit": "c" * 40}
        for field, update, message in (
                ("reference_build", wrong_origin, "reference build origin changed"),
                ("reference_build", dict(row["reference_build"], build_cpus=[7.0]), "reference build origin changed"),
                ("reference_build", [], "invalid reference build record"),
                ("stripped_bytes", row["stripped_bytes"] + 1, "reference executable metadata changed")):
            with self.subTest(field=field), patch.dict(row, {field: update}):
                (out / "build.json").write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, message):
                    verify(out, manifest)
                with self.assertRaisesRegex(ValueError, message):
                    read_references(out, ["nethttp"])
        retained.write_bytes(raw + b"\n")
        with self.assertRaisesRegex(ValueError, "reference build manifest changed"):
            verify(out, manifest)


if __name__ == "__main__":
    unittest.main()
