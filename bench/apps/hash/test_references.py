"""Check receipt continuity and reject inconsistent hash reference builds."""
import copy
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import hash_references as refs
import run
from hash_build import portable_command, reference_command, reference_environment


class ReferenceReuseTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.donor = self.root / "donor"
        self.copy = self.root / "copy"
        self.host = dict(machine="x86_64", cpu_model="test", system="Linux", tools={}, versions={})
        self.sources = {f"bench/apps/hash/{path}": "a" * 64 for paths in refs.INPUTS.values() for path in paths}
        self.first = self.preparation(self.donor, "openssl")
        self.c = self.first["binaries"]["c"]
        libraries = patch.object(refs, "runtime_libraries", return_value={})
        self.runtime = libraries.start()
        self.addCleanup(libraries.stop)

    def preparation(self, directory, group):
        rows = {name: self.files(directory, name) for name in refs.GROUPS[group]}
        return dict(group=group, base="b" * 40, host=self.host, build_cpus=[1, 2],
                    binaries=rows, sources=dict(self.sources, **{refs.REUSE_SOURCE: "c" * 64}))

    def files(self, directory, name):
        row = dict(build_ns=100, runtime_libraries={})
        for prefix, path in (("", directory / "bin" / name), ("stripped_", directory / "bin/stripped" / name)):
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = name.encode() + prefix.encode()
            path.write_bytes(payload)
            row.update({f"{prefix}bytes": len(payload), f"{prefix}sha256": sha256(payload).hexdigest()})
        if name != "qq":
            work = Path("$WORK")
            row["command"] = portable_command(reference_command(name, work), work)
            row.update(reference_environment(name, {})[1])
        return row

    def save(self, record, directory=None):
        raw = json.dumps(record).encode()
        (self.donor if directory is None else directory).joinpath("prepared.json").write_bytes(raw)
        return raw

    def read(self, record, names=("c",), *, host=None, sources=None):
        self.save(record)
        return refs.read_references(self.donor, names, self.sources if sources is None else sources,
                                    self.host if host is None else host)

    def test_second_copy_retains_original_build_and_pins_donor(self):
        original, rows = self.read(self.first)
        refs.copy_references(self.donor, self.copy, rows)
        receipt = self.copy / refs.REFERENCE_MANIFEST
        receipt.write_bytes(original)
        second = dict(self.first, base="f" * 40, host=dict(self.host, versions={"clang": "second"}),
                      binaries={"qq": self.files(self.copy, "qq"), **rows})
        prepared = self.save(second, self.copy)
        raw, reused_again = refs.read_references(self.copy, ("c",), self.sources, self.host)
        reference = reused_again["c"]["reference_build"]
        self.assertEqual(raw, prepared)
        self.assertEqual(reference["donor_sha256"], sha256(prepared).hexdigest())
        self.assertEqual(reference["origin"], dict(prepared_sha256=sha256(original).hexdigest(),
                                                   base=self.first["base"], build_cpus=[1, 2],
                                                   build_ns=100, host=self.host))
        self.assertIsNone(reused_again["c"]["build_ns"])
        self.assertEqual(reused_again["c"]["command"], self.c["command"])
        receipt.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "receipt changed"):
            refs.read_references(self.copy, ("c",), self.sources, self.host)
        receipt.write_bytes(original)
        second["binaries"]["c"]["reference_build"]["origin"]["base"] = "e" * 40
        self.save(second, self.copy)
        with self.assertRaisesRegex(ValueError, "receipt changed"):
            refs.read_references(self.copy, ("c",), self.sources, self.host)
        receipt.unlink()
        with self.assertRaisesRegex(ValueError, "missing reference manifest"):
            refs.read_references(self.copy, ("c",), self.sources, self.host)

    def test_legacy_copy_requires_an_explicit_origin_revision(self):
        self.first["sources"].pop(refs.REUSE_SOURCE)
        self.c.update(reused=True, reused_from="d" * 40, build_ns=None)
        _, rows = self.read(self.first)
        self.assertIsNone(rows["c"]["reference_build"]["origin"])
        self.assertEqual(rows["c"]["reused_from"], "d" * 40)
        self.c.pop("reused_from")
        with self.assertRaisesRegex(ValueError, "missing reference build receipt"):
            self.read(self.first)

    def test_missing_or_malformed_reuse_provenance(self):
        self.c.update(reused=True, reused_from="d" * 40, build_ns=None)
        for row in (self.c, {key: value for key, value in self.c.items() if key != "reused"},
                    {key: value for key, value in self.c.items() if key not in ("reused", "build_ns", "reused_from")}):
            self.first["binaries"]["c"] = row
            with self.assertRaisesRegex(ValueError, "missing reference build receipt"):
                self.read(self.first)
        self.first["binaries"]["c"] = dict(self.c, reference_build={"donor_sha256": "0" * 64, "origin": {}})
        with self.assertRaisesRegex(ValueError, "invalid reference origin"):
            self.read(self.first)
        self.first["binaries"]["qq"]["reference_build"] = {}
        with self.assertRaisesRegex(ValueError, "qq must have its own build receipt"):
            self.read(self.first)

    def test_rejects_changed_sources_and_unavailable_native_cpu(self):
        cases = (("sources", dict(sources={**self.sources, "bench/apps/hash/hash.c": "0" * 64})),
                 ("binary set", dict(names=("c", "rust"))),
                 ("CPU", dict(host=dict(self.host, cpu_model="different"))))
        for message, kwargs in cases:
            with self.subTest(case=message), self.assertRaisesRegex(ValueError, message):
                self.read(self.first, **kwargs)
        self.first["host"] = dict(self.host, cpu_model="unavailable")
        with self.assertRaisesRegex(ValueError, "CPU"):
            self.read(self.first, host=self.first["host"])

    def test_all_donor_rows_checked_when_reusing_a_subset(self):
        full = self.preparation(self.donor, "full")
        self.read(full)
        source = "bench/apps/hash/rust/hash.rs"
        pin = full["sources"].pop(source)
        with self.assertRaisesRegex(ValueError, "missing reference source digest for rust"):
            self.read(full)
        full["sources"][source] = pin
        (self.donor / "bin/stripped/rust").unlink()
        with self.assertRaisesRegex(ValueError, "changed reference executable.*rust"):
            self.read(full)
        full["binaries"].pop("rust")
        with self.assertRaisesRegex(ValueError, "donor binary set"):
            self.read(full)

    def test_checks_release_commands_and_tool_profiles(self):
        full = self.preparation(self.donor, "full")
        changes = {"c": ("-O3", "-O0"), "go": ("-trimpath", "-gcflags=-N"), "rust": ("--release", ""),
                   "zig-fast": ("-O fast", "-O Debug"), "zig-safe": ("-O safe", "-O Debug"),
                   "blood": ("--release", "--debug")}
        for name, (release, other) in changes.items():
            tampered = copy.deepcopy(full)
            row = tampered["binaries"][name]
            row["command"] = row["command"].replace(release, other)
            with self.subTest(program=name), self.assertRaisesRegex(ValueError, f"release command for {name}"):
                self.read(tampered)
        for name, field in (("go", "go_environment"), ("rust", "cargo_environment"), ("rust", "cargo_incremental")):
            tampered = copy.deepcopy(full)
            tampered["binaries"][name].pop(field)
            with self.subTest(setting=field), self.assertRaisesRegex(ValueError, f"release environment for {name}"):
                self.read(tampered)
        full["sources"].pop(refs.REUSE_SOURCE)
        full["binaries"]["go"].pop("go_environment")
        self.read(full, ("c", "rust"))
        with self.assertRaisesRegex(ValueError, "release environment for go"):
            self.read(full, refs.GROUPS["full"][1:])

    def test_rejects_linked_receipts_directories_and_binaries(self):
        self.save(self.first)
        for path in ("prepared.json", "bin", "bin/stripped", "bin/c", "bin/stripped/c"):
            file = self.donor / path
            outside = self.root / "outside"
            file.rename(outside)
            try:
                file.symlink_to(outside, target_is_directory=outside.is_dir())
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "symlink"):
                    refs.read_references(self.donor, ("c",), self.sources, self.host)
            finally:
                file.unlink()
                outside.rename(file)
        (self.donor / refs.REFERENCE_MANIFEST).symlink_to(self.root / "missing")
        with self.assertRaisesRegex(ValueError, "symlink"):
            refs.verify_references(self.donor, self.first)
        with self.assertRaisesRegex(ValueError, "unknown reference program"):
            refs.binary_files(self.donor, "../outside", self.c)

    def test_copied_files_are_verified_in_both_forms(self):
        _, rows = self.read(self.first)
        for path in ("bin/c", "bin/stripped/c"):
            file = self.donor / path
            data = file.read_bytes()
            file.write_bytes(b"x" * len(data))
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "changed reference executable"):
                refs.copy_references(self.donor, self.copy, rows)
            file.write_bytes(data)
        self.copy.mkdir()
        (self.copy / "bin").symlink_to(self.donor / "bin", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            refs.copy_references(self.donor, self.copy, rows)

    def test_invalid_runtime_fails_before_build_or_fixture_generation(self):
        args = SimpleNamespace(work=self.copy, qq=Path(__file__), group="openssl", reuse_references=self.donor)
        valid = {"libc.so.6": {"sha256": "0" * 64, "bytes": 1}}
        for libraries, message in (({"libc.so.6": {"sha256": "0" * 64, "bytes": True}}, "invalid recorded"),
                                   (valid, "runtime libraries changed")):
            self.c["runtime_libraries"] = libraries
            self.save(self.first)
            with (patch.object(run, "source_snapshot", return_value=self.sources),
                  patch.object(run, "host_info", return_value=self.host), patch.object(run, "build_all") as build,
                  patch("fixtures.prepare") as fixtures, self.assertRaisesRegex(ValueError, message)):
                run.prepare(args)
            build.assert_not_called()
            fixtures.assert_not_called()


if __name__ == "__main__":
    unittest.main()
