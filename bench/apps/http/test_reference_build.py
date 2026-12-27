"""Check that a reused server stays bound to its source and build receipts."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from build import (LABEL, REFERENCE_MANIFEST, copy_reference, digest, fingerprints,
                   inputs, prepare, read_references)
from run import verify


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
                     "GOWORK": str(self.path / "go.work")}
        expected = {"GOFLAGS": "", "GOENV": "off", "GOWORK": "off"}
        for name in ("nethttp", "fasthttp"):
            with self.subTest(name=name), patch.dict(os.environ, overrides):
                _, argv, child, settings = prepare(self.path, name, None, [0, 1], None, {})
                self.assertEqual({key: child[key] for key in expected}, expected)
                self.assertEqual(settings["go_environment"], expected)
                self.assertEqual("-tags" in argv, name == "fasthttp")
                if name == "fasthttp":
                    self.assertEqual(argv[argv.index("-tags") + 1], name)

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
        manifest = dict(self.manifest, harness={}, launcher_sha256=digest(launcher), arms={"nethttp": row})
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
        retained.write_bytes(raw + b"\n")
        with self.assertRaisesRegex(ValueError, "reference build manifest changed"):
            verify(out, manifest)


if __name__ == "__main__":
    unittest.main()
