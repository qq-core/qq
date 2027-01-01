"""Check receipt continuity and reject inconsistent hash reference builds."""
import copy
import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import hash_references as refs
import run
from apps.flagship import APPS
from hash_build import GO_DRIVER, GoDriver, portable_command, reference_command, reference_environment


def release_settings(name, *, pinned=False):
    work = Path("$WORK")
    go = GO_DRIVER if name == "go" and pinned else None
    command = portable_command(reference_command(name, work, go=go), work)
    return dict(command=command, **reference_environment(name, {}, go=go)[1])


class ReferenceFixture:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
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
            row.update(release_settings(name))
        return row

    def save(self, record, directory=None):
        raw = json.dumps(record).encode()
        (self.donor if directory is None else directory).joinpath("prepared.json").write_bytes(raw)
        return raw

    def read(self, record, names=("c",), *, host=None, sources=None):
        self.save(record)
        return refs.read_references(self.donor, names, self.sources if sources is None else sources,
                                    self.host if host is None else host)


class ReferenceReuseTest(ReferenceFixture, unittest.TestCase):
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

    def test_optional_binary_inputs_must_match_the_source_snapshot(self):
        self.sources["bench/apps/hash/rust/Cargo.lock"] = "b" * 64
        info = self.preparation(self.donor, "rust")
        rust = info["binaries"]["rust"]
        inputs = {Path(path).name: self.sources[f"bench/apps/hash/{path}"] for path in refs.INPUTS["rust"]}
        rust["source_sha256"] = inputs
        _, rows = self.read(info, ("rust",))
        self.assertEqual(rows["rust"]["source_sha256"], inputs)
        changed = {**inputs, "Cargo.lock": "0" * 64}
        missing = {key: value for key, value in inputs.items() if key != "hash.rs"}
        for bad in (changed, missing, dict(inputs, extra="a" * 64), None):
            rust["source_sha256"] = bad
            with self.subTest(donor=bad), self.assertRaisesRegex(ValueError, "source.*rust"):
                self.read(info)
            with self.subTest(prepared=bad), self.assertRaisesRegex(ValueError, "source.*rust"):
                refs.verify_references(self.donor, info)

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

    def test_same_executable_under_multiple_program_names(self):
        for name in ("qq", "rust"):
            full = self.preparation(self.donor, "rust")
            binary = full["binaries"][name]
            for key in ("sha256", "bytes", "stripped_sha256", "stripped_bytes"):
                full["binaries"]["c"][key] = binary[key]
            for path in (self.donor / "bin", self.donor / "bin/stripped"):
                (path / "c").write_bytes((path / name).read_bytes())
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "same executable"):
                refs.verify_references(self.donor, full)
            with self.subTest(donor=name), self.assertRaisesRegex(ValueError, "same executable"):
                self.read(full)

    def test_checks_release_commands_and_tool_profiles(self):
        full = self.preparation(self.donor, "full")
        full["host"] = dict(self.host, tools={"go": {"name": "go", "sha256": "d" * 64}},
                            versions={"go": "go version go1.27.5 linux/amd64"})
        full["binaries"]["go"].update(release_settings("go", pinned=True))
        refs.verify_references(self.donor, full)
        changes = {"c": ("-O3", "-O0"), "go": ("-trimpath", "-gcflags=-N"), "rust": ("--release", ""),
                   "zig-fast": ("-O fast", "-O Debug"), "zig-safe": ("-O safe", "-O Debug"),
                   "blood": ("--release", "--debug")}
        for name, (release, other) in changes.items():
            tampered = copy.deepcopy(full)
            row = tampered["binaries"][name]
            row["command"] = row["command"].replace(release, other)
            message = f"release command for {name}"
            with self.subTest(fresh=name), self.assertRaisesRegex(ValueError, message):
                refs.verify_references(self.donor, tampered)
            with self.subTest(donor=name), self.assertRaisesRegex(ValueError, message):
                self.read(tampered)
        for name, field in (("go", "go_environment"), ("rust", "cargo_environment"), ("rust", "cargo_incremental")):
            tampered = copy.deepcopy(full)
            tampered["binaries"][name].pop(field)
            message = f"release environment for {name}"
            with self.subTest(fresh=field), self.assertRaisesRegex(ValueError, message):
                refs.verify_references(self.donor, tampered)
            with self.subTest(donor=field), self.assertRaisesRegex(ValueError, message):
                self.read(tampered)
        full["sources"].pop(refs.REUSE_SOURCE)
        full["binaries"]["go"].update(release_settings("go"))
        full["binaries"]["go"].pop("go_environment")
        self.read(full, ("c", "rust"))
        with self.assertRaisesRegex(ValueError, "release environment for go"):
            self.read(full, refs.GROUPS["full"][1:])

    def test_go_target_settings_are_required_together(self):
        full = self.preparation(self.donor, "rust-go")
        full["host"] = dict(self.host, tools={"go": {"name": "go", "sha256": "d" * 64}},
                            versions={"go": "go version go1.27.5 linux/amd64"})
        row = full["binaries"]["go"]
        row.update(release_settings("go", pinned=True))
        settings = row["go_environment"]
        keys = ("GOOS", "GOARCH", "GOAMD64", "GOARM64", "GOEXPERIMENT")
        self.assertEqual({k: settings.get(k) for k in keys}, dict.fromkeys(keys, ""))
        for key in keys:
            del settings[key]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "release environment for go"):
                self.read(full, ("go",))
            settings[key] = ""
        for key in keys:
            del settings[key]
        with self.assertRaisesRegex(ValueError, "release environment for go"):
            refs.verify_references(self.donor, full)
        _, rows = self.read(full, ("go",))
        self.assertEqual(rows["go"]["go_environment"], settings)

    def test_previous_go_donor_preserves_its_recorded_origin(self):
        full = self.preparation(self.donor, "rust-go")
        previous = dict(self.host, tools={"go": {"name": "go", "sha256": "d" * 64}},
                        versions={"go": "go version go1.27.5 linux/amd64"})
        full["host"] = previous
        full["binaries"]["go"]["go_environment"] = {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off"}
        with patch("hash_build.go_toolchain", side_effect=AssertionError("selected Go for an archived binary")):
            _, rows = self.read(full, ("go",))
        self.assertEqual(rows["go"]["reference_build"]["origin"]["host"], previous)
        self.assertEqual(rows["go"]["go_environment"], {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off"})

    def test_pinned_go_donor_checks_the_original_host_on_further_reuse(self):
        full = self.preparation(self.donor, "rust-go")
        full["host"] = dict(self.host, tools={"go": {"name": "go", "sha256": "d" * 64}},
                            versions={"go": "go version go1.27.5 linux/amd64"})
        full["binaries"]["go"].update(release_settings("go", pinned=True))
        raw, rows = self.read(full, refs.GROUPS["rust-go"][1:])
        refs.copy_references(self.donor, self.copy, rows)
        (self.copy / refs.REFERENCE_MANIFEST).write_bytes(raw)
        second = dict(full, host=self.host, binaries={"qq": self.files(self.copy, "qq"), **rows})
        self.save(second, self.copy)
        _, third = refs.read_references(self.copy, ("go",), self.sources, self.host)
        original = third["go"]["reference_build"]["origin"]
        self.assertEqual(original["host"], full["host"])
        self.assertEqual(original["prepared_sha256"], sha256(raw).hexdigest())

        second["binaries"]["go"]["reference_build"]["origin"]["host"] = self.host
        self.save(second, self.copy)
        with self.assertRaisesRegex(ValueError, "invalid selected Go toolchain receipt"):
            refs.read_references(self.copy, ("go",), self.sources, self.host)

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

    def test_builds_go_locally_and_reuses_exact_c_and_rust_receipts(self):
        full = self.preparation(self.donor, "full")
        full["sources"].pop(refs.REUSE_SOURCE)
        full["binaries"]["go"].pop("go_environment")
        donor = self.save(full)
        sources = {**self.sources, refs.REUSE_SOURCE: "c" * 64}
        driver = GoDriver(self.root / "toolchain/bin/go", "go version go1.27.5 linux/amd64", "d" * 64)
        go_host = dict(self.host, tools={"go": {"name": "go", "sha256": driver.sha256}},
                       versions={"go": driver.version})
        args = SimpleNamespace(work=self.copy, qq=Path(__file__), group="rust-go",
                               reuse_references=self.donor, build_reference=["go"],
                               linux_archive=None, linux_all_archive=None)

        def build(work, qq, programs, *, go):
            self.assertIs(go, driver)
            (work / "timer").write_bytes(b"timer")
            rows = {name: self.files(work, name) for name in programs}
            template = Path("$WORK")
            rows["go"]["command"] = portable_command(reference_command("go", template, go=GO_DRIVER), template)
            rows["go"].update(reference_environment("go", {}, go=driver.path)[1])
            return rows

        with (patch.object(run, "source_snapshot", return_value=sources),
              patch.object(run, "go_toolchain", return_value=driver) as select,
              patch.object(run, "host_info", return_value=go_host) as host,
              patch.object(run, "build_all", side_effect=build) as builder,
              patch.object(run, "source_tokens", return_value={}),
              patch.object(run, "execute", return_value="qq 0.8.21"),
              patch.object(run, "check_qq", return_value=dict.fromkeys(run.ROOT_CHECKS + run.GRAPH_COUNTS, 0)),
              patch.object(run, "verify_qq_build"), patch.object(run, "runtime_libraries", return_value={}),
              patch.object(run, "check_all") as parity, patch("fixtures.prepare", return_value={})):
            run.prepare(args)
        programs = ("qq", "c", "go", "rust")
        select.assert_called_once_with()
        builder.assert_called_once_with(self.copy, args.qq.resolve(), ("qq", "go"), go=driver)
        host.assert_called_once_with(programs, built=("qq", "go"), go=driver)
        parity.assert_called_once_with(self.copy, programs)
        prepared = json.loads((self.copy / "prepared.json").read_bytes())
        self.assertEqual(prepared["build_references"], ["go"])
        self.assertEqual((self.copy / refs.REFERENCE_MANIFEST).read_bytes(), donor)
        for name in ("c", "rust"):
            row = prepared["binaries"][name]
            self.assertEqual(row["reference_build"]["origin"]["prepared_sha256"], sha256(donor).hexdigest())
            self.assertEqual((self.copy / "bin" / name).read_bytes(), (self.donor / "bin" / name).read_bytes())
        _, rows = refs.read_references(self.copy, ("go", "rust"), sources, go_host)
        self.assertEqual(rows["go"]["reference_build"]["origin"]["host"], go_host)
        self.assertEqual(rows["rust"]["reference_build"]["origin"]["prepared_sha256"], sha256(donor).hexdigest())

        without_driver = dict(prepared, host=dict(go_host, tools={}))
        with self.assertRaisesRegex(ValueError, "invalid selected Go toolchain receipt"):
            refs.verify_references(self.copy, without_driver)

        without_selection = dict(prepared)
        without_selection.pop("build_references")
        with self.assertRaisesRegex(ValueError, "incomplete reference build receipt"):
            refs.verify_references(self.copy, without_selection)
        wrong_selection = dict(prepared, build_references=["rust"])
        with self.assertRaisesRegex(ValueError, "reference selection disagrees"):
            refs.verify_references(self.copy, wrong_selection)
        prepared["binaries"]["go"].pop("go_environment")
        with self.assertRaisesRegex(ValueError, "invalid reference release environment for go"):
            refs.verify_references(self.copy, prepared)

    def test_rejects_invalid_local_reference_selection_before_preparation(self):
        args = SimpleNamespace(work=self.copy, qq=Path(__file__), group="rust-go")
        cases = [(None, ["go"]), (self.donor, ["go", "go"]),
                 (self.donor, ["blood"]), (self.donor, ["c", "go", "rust"])]
        for donor, selected in cases:
            with self.subTest(selected=selected, donor=donor), self.assertRaisesRegex(ValueError, "build-reference"):
                run.prepare(SimpleNamespace(**vars(args), reuse_references=donor, build_reference=selected))
            self.assertFalse(self.copy.exists())

    def test_nested_work_preserves_donor_fixtures(self):
        self.read(self.first)
        root = self.donor / "tree" / "small"
        root.mkdir(parents=True)
        (root / "input").write_bytes(b"data")
        before = run.tree_fingerprint(root)
        self.copy.symlink_to(root, target_is_directory=True)
        for path in (root, self.copy):
            args = SimpleNamespace(work=path / "new" / "work", qq=Path(__file__), group="openssl",
                                   reuse_references=self.donor, build_reference=[])
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "donor fixtures"):
                run.prepare(args)
            self.assertEqual(run.tree_fingerprint(root), before)

    def test_tokenizer_failure_leaves_work_reusable(self):
        args = SimpleNamespace(work=self.copy, qq=Path(__file__), group="openssl",
                               reuse_references=None, build_reference=[])
        with (patch.object(run, "check_qq"), patch.object(run, "source_snapshot", return_value={}),
              patch.object(run, "build_all", side_effect=AssertionError("started a build")),
              patch.object(run, "source_tokens", side_effect=RuntimeError("missing tokenizer")),
              self.assertRaisesRegex(RuntimeError, "missing tokenizer")):
            run.prepare(args)
        self.assertEqual(list(self.copy.iterdir()), [])

    def test_js_tokenizer_counts_only_the_selected_sources_and_pretty_qq(self):
        manifest = {"name": "js-tiktoken", "version": "1.2.3"}
        (self.root / "package.json").write_text(json.dumps(manifest))
        test = 'test "inline":\n assert(true)\n'
        (self.root / "hash.qq").write_text(test + "main() int: 0\n")
        (self.root / "helper.qq").write_text("helper() int: 1\n")
        (self.root / "hash.c").write_text("hash.c")
        counts = {"main() int: 0\n": 10, "helper() int: 1\n": 7, "hash.c": 20, "pretty/hash.qq": 12,
                  "pretty/helper.qq": 8, test: 6, "": 0}

        def pretty(cmd, **_):
            name = Path(cmd[-1]).name
            prefix = test.replace(" assert", "    assert") if name == "hash.qq" else ""
            return SimpleNamespace(returncode=0, stdout=prefix + "pretty/" + name)

        def tokenize(texts):
            self.assertCountEqual(texts.values(), counts)
            return {key: {"o200k": counts[text]} for key, text in texts.items()}

        with (patch.dict(os.environ, QQ_TIKTOKEN_PATH=str(self.root)),
              patch.dict(APPS, hash=("hash.qq", "helper.qq")), patch("hash_build.HERE", self.root),
              patch("agent_cost.compare_langs.tokenize_batch", tokenize),
              patch("agent_cost.compare_langs.subprocess.run", side_effect=pretty)):
            result = run.source_tokens("qq", refs.GROUPS["openssl"])
        self.assertEqual(result, dict(prod_o200k={"qq": 17, "c": 20}, test_o200k={"qq": 6, "c": 0},
                                      qq_pretty_prod_o200k=20, tokenizer_version="js-tiktoken 1.2.3"))

    def test_invalid_runtime_fails_before_build_or_fixture_generation(self):
        args = SimpleNamespace(work=self.copy, qq=Path(__file__), group="openssl",
                               reuse_references=self.donor, build_reference=[])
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
