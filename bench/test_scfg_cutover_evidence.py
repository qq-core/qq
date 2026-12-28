# SPDX-License-Identifier: Apache-2.0
"""Check the fail-closed join of the three cutover reports."""
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import safety_cfg_cutover as gate
    from . import scfg_cutover_evidence as evidence
    from .cases import Case
else:
    import safety_cfg_cutover as gate
    import scfg_cutover_evidence as evidence
    from cases import Case

COMPILERS = {"stage0": "1" * 64, "selfhost": "2" * 64}
SDK = "3" * 64
FIXTURES = "4" * 64
STATIC = "5" * 64


def write(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def reports():
    def common(label):
        compilers = {stage: {"sha256": value, "path": f"/{label}/{stage}"} for stage, value in COMPILERS.items()}
        return {"version": 1, "ok": True, "inputs": {"compilers": compilers,
                                                     "sdk": evidence.sdk_identity(Path(f"/{label}/std"), SDK)}}

    static = dict(common("static"), complete=True, static_gate_passed=True, runtime_manifest_sha256=FIXTURES,
                  static_manifest_sha256=STATIC)
    coverage = {"stage0": dict(exact=2, delegated=1, substituted=0, unavailable=0),
                "selfhost": dict(exact=3, delegated=0, substituted=0, unavailable=0)}
    completed = {stage: dict(planned=row["exact"], ordinary=row["exact"], cutover=row["exact"])
                 for stage, row in coverage.items()}
    runtime = dict(common("runtime"), runtime_verified=True, host_runtime_verified=True, manifest_sha256=FIXTURES,
                   target_coverage=coverage, completed=completed, selected=2, total=2)
    fuzz = dict(common("fuzz"), fuzz_verified=True, full_campaign=True, ordinary_parity_verified=True,
                checker="scfg")
    return static, runtime, fuzz


class EvidenceTests(unittest.TestCase):
    def test_identical_inputs_can_come_from_separate_checkouts(self):
        self.assertEqual(evidence.match_reports(*reports()), {
            "version": 1, "cutover_ready": True, "compilers": COMPILERS,
            "sdk_sha256": SDK, "runtime_manifest_sha256": FIXTURES, "static_manifest_sha256": STATIC,
        })

    def test_incomplete_reports_and_wrong_modes_block_cutover(self):
        for index, key, value in ((0, "complete", False), (0, "static_gate_passed", 1),
                                  (1, "runtime_verified", False), (1, "host_runtime_verified", "true"),
                                  (2, "fuzz_verified", False), (2, "full_campaign", False),
                                  (2, "ordinary_parity_verified", False),
                                  (0, "version", True), (2, "checker", "ordinary")):
            with self.subTest(key=key):
                rows = reports()
                rows[index][key] = value
                with self.assertRaises(evidence.GateError):
                    evidence.match_reports(*rows)

    def test_changes_to_exact_inputs_block_cutover(self):
        for index, path, value, error in (
                (1, ("inputs", "compilers", "stage0", "sha256"), "5" * 64, "compiler hashes differ"),
                (2, ("inputs", "compilers", "selfhost", "sha256"), COMPILERS["stage0"], "must be distinct"),
                (2, ("inputs", "sdk", "sha256"), "5" * 64, "SDK hash differs"),
                (1, ("manifest_sha256",), "5" * 64, "fixture manifest differs"),
                (0, ("runtime_manifest_sha256",), None, "invalid static runtime_manifest_sha256"),
                (0, ("static_manifest_sha256",), None, "invalid static static_manifest_sha256"),
                (2, ("inputs", "sdk"), None, "missing fuzz SDK sha256")):
            with self.subTest(path=path):
                rows = reports()
                parent = rows[index]
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                with self.assertRaisesRegex(evidence.GateError, error):
                    evidence.match_reports(*rows)

    def test_all_producers_must_attest_the_regular_sdk_tree_format(self):
        self.assertEqual(evidence.sdk_identity("std", SDK),
                         {"path": "std", "sha256": SDK, "format": "regular-tree-v1"})
        for index, label in enumerate(("static", "runtime", "fuzz")):
            with self.subTest(label=label):
                rows = reports()
                sdk = rows[index]["inputs"]["sdk"]
                sdk.pop("format")
                with self.assertRaisesRegex(evidence.GateError, f"missing {label} SDK format"):
                    evidence.match_reports(*rows)
                sdk["format"] = "file-list-v0"
                with self.assertRaisesRegex(evidence.GateError, f"unsupported {label} SDK format"):
                    evidence.match_reports(*rows)

    def test_runtime_success_flags_cannot_override_missing_target_coverage(self):
        for path, value, error in (
                (("selected",), 1, "incomplete fixture selection"),
                (("total",), True, "incomplete fixture selection"),
                (("target_coverage",), {}, "invalid runtime target coverage stages"),
                (("target_coverage", "stage0"), {}, "invalid runtime stage0 target coverage counts"),
                (("target_coverage", "stage0", "delegated"), -1, "invalid runtime stage0 target coverage counts"),
                (("target_coverage", "stage0", "exact"), True, "invalid runtime stage0 target coverage counts"),
                (("target_coverage", "selfhost", "substituted"), 1, "did not execute all requested targets"),
                (("target_coverage", "stage0", "unavailable"), 1, "did not execute all requested targets"),
                (("target_coverage", "selfhost", "delegated"), 1, "Selfhost delegated target execution"),
                (("completed", "selfhost", "planned"), 4, "completed counts differ from exact target count"),
                (("completed", "selfhost", "ordinary"), 2, "completed counts differ from exact target count"),
                (("completed", "stage0", "cutover"), 1, "completed counts differ from exact target count"),
                (("completed", "stage0", "ordinary"), 2.0, "invalid runtime stage0 completed counts")):
            with self.subTest(path=path):
                rows = reports()
                parent = rows[1]
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                with self.assertRaisesRegex(evidence.GateError, error):
                    evidence.match_reports(*rows)

    def test_runtime_profile_totals_cover_fixtures_and_match_between_stages(self):
        for stage0, selfhost, error in (
                (1, 1, "fewer target profiles than selected fixtures"),
                (2, 3, "compiler target profile counts differ")):
            with self.subTest(stage0=stage0, selfhost=selfhost):
                rows = reports()
                runtime = rows[1]
                for stage, exact in (("stage0", stage0), ("selfhost", selfhost)):
                    runtime["target_coverage"][stage].update(exact=exact, delegated=0)
                    runtime["completed"][stage] = dict(planned=exact, ordinary=exact, cutover=exact)
                with self.assertRaisesRegex(evidence.GateError, error):
                    evidence.match_reports(*rows)

    def test_fixture_manifest_covers_source_and_runtime_expectations(self):
        run = Case("fixture", "arithmetic", "run", "pass", "main(): _=0\n")
        static = Case("static", "arithmetic", "check", "pass", "")
        manifest = evidence.runtime_manifest([run])
        self.assertEqual(manifest, evidence.runtime_manifest([static, run]))
        for variant in (replace(run, expected="trap:0x05"), replace(run, code="main(): _=1\n"),
                        replace(run, extra_files=(("support.qq", "f(): _=0\n"),)),
                        replace(run, profiles=(("interp", ("-t", "interp")),))):
            self.assertNotEqual(manifest, evidence.runtime_manifest([variant]))

    def test_static_manifest_covers_check_only_fixtures_and_repository_sources(self):
        fixture = Case("check", "scope", "check", "pass", "f() int: 0\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sdk = root / "std"
            source = write(root, "std/math.qq", "pi() int: 3\n")
            for name in ("selfhost/src/support.qq", "selfhost/mir/emit.qq", "selfhost/qq.toml", "tests/qq/use.qq"):
                write(root, name, "original\n")

            def fingerprint(case=fixture, local=None):
                return evidence.static_manifest(root, [case], evidence.sdk_digest(sdk), local or {})

            initial = fingerprint()
            for variant in (replace(fixture, code="f() int: 1\n"),
                            replace(fixture, check_flags=("--warn-leaks",)),
                            replace(fixture, extra_files=(("support.qq", "g() int: 0\n"),))):
                self.assertEqual(evidence.runtime_manifest([fixture]), evidence.runtime_manifest([variant]))
                self.assertNotEqual(initial, fingerprint(variant))
            for path in (root / "selfhost/src/support.qq", root / "selfhost/mir/emit.qq",
                         root / "selfhost/qq.toml", root / "tests/qq/use.qq", source):
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                self.assertNotEqual(initial, fingerprint())
                path.write_bytes(original)
            self.assertNotEqual(initial, fingerprint(local={"stage0": [(2, "std")]}))

    def test_static_runner_rejects_a_source_change_during_the_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = write(root, "selfhost/src/support.qq", "f() int: 0\n")
            binaries = [write(root, name, name) for name in ("qqc", "qq")]
            for binary in binaries:
                binary.chmod(0o700)
            entry = gate.Entry("matrix", Case("check", "scope", "check", "pass", "f(): _=0\n"))

            def probe(_binary, _case, path, *_rest):
                return [], dict(frontend_ok=True, fns_checked=1, globals_checked=1,
                                global_coverage=[dict(file=str(path), declared=1, checked=1)],
                                function_coverage=[dict(file=str(path), declared=1, checked=1, empty=0)]), 0

            def run(*_args):
                source.write_text("f() int: 1\n", encoding="utf-8")
                return [dict(group="matrix", case="check", ok=True)]

            with patch.object(gate, "entries", return_value=[entry]), patch.object(gate, "invoke", side_effect=probe), \
                    patch.object(gate, "run_entries", side_effect=run), patch("sys.stdout", new_callable=StringIO) as output:
                args = ["--qq", str(binaries[0]), "--selfhost", str(binaries[1]), "--root", str(root), "--group", "matrix"]
                self.assertEqual(1, gate.main(args))
            report = json.loads(output.getvalue())
            self.assertFalse(report["static_gate_passed"])
            self.assertIn("static source inputs changed", report["error"])

    def test_sdk_digest_preserves_component_order_and_checks_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            sdk = Path(directory).resolve()
            write(sdk, "a.qq", "a")
            write(sdk, "Z.qq", "z")
            write(sdk, "a/module.qq", "m")
            files = evidence.tree_files(sdk)
            records = evidence.file_records(files, sdk)
            self.assertEqual([name for name, _ in records], ["Z.qq", "a/module.qq", "a.qq"])
            self.assertEqual(evidence.sdk_digest(sdk), evidence.content_digest(records))

    def test_sdk_digest_rejects_file_directory_and_dangling_links(self):
        with tempfile.TemporaryDirectory() as directory:
            sdk = Path(directory).resolve()
            write(sdk, "modules/sample.qq", "f() int: 0\n")
            link = sdk / "alias"
            for target in ("modules/sample.qq", "modules", "missing"):
                with self.subTest(target=target):
                    try:
                        link.symlink_to(target, target_is_directory=target == "modules")
                    except (NotImplementedError, OSError) as error:
                        self.skipTest(f"symlinks unavailable: {error}")
                    with self.assertRaisesRegex(evidence.GateError, "linked input path"):
                        evidence.sdk_digest(sdk)
                    link.unlink()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs unavailable")
    def test_sdk_digest_rejects_special_files(self):
        with tempfile.TemporaryDirectory() as directory:
            sdk = Path(directory).resolve()
            write(sdk, "math.qq", "pi() int: 3\n")
            os.mkfifo(sdk / "pipe")
            with self.assertRaisesRegex(evidence.GateError, "not a regular input file"):
                evidence.sdk_digest(sdk)

    def test_local_sdk_footprint_checks_both_executable_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "tree"
            sdk = root / "std"
            layout = root / "layout"
            binaries = {"stage0": layout / "target/release/qqc", "selfhost": layout / "bin/qq"}
            code = "pi() int: 3\n"
            write(sdk, "math.qq", code)
            sdk_hash = evidence.sdk_digest(sdk)
            self.assertEqual(evidence.local_sdk_footprint(binaries, sdk, sdk_hash),
                             {"stage0": [(3, "std")], "selfhost": [(2, "std")]})
            adjacent = write(layout, "std/math.qq", code)
            self.assertEqual(evidence.local_sdk_footprint(binaries, sdk, sdk_hash),
                             {"stage0": [(2, "std"), (3, "std")], "selfhost": [(1, "std"), (2, "std")]})
            adjacent.write_text("pi() int: 4\n", encoding="utf-8")
            with self.assertRaisesRegex(evidence.GateError, "stage0 executable-relative SDK differs"):
                evidence.local_sdk_footprint(binaries, sdk, sdk_hash)

    def test_cli_refuses_duplicate_fields_and_still_returns_json(self):
        with tempfile.TemporaryDirectory() as directory:
            args = []
            for name, report in zip(("static", "runtime", "fuzz"), reports()):
                path = Path(directory) / f"{name}.json"
                text = json.dumps(report)
                if name == "runtime":
                    text = text.replace('"version": 1', '"version": 2, "version": 1', 1)
                path.write_text(text)
                args.extend((f"--{name}", str(path)))
            with patch("sys.stdout", new_callable=StringIO) as output:
                self.assertEqual(1, evidence.main(args))
            verdict = json.loads(output.getvalue())
            self.assertFalse(verdict["cutover_ready"])
            self.assertIn("duplicate", verdict["error"])


if __name__ == "__main__":
    unittest.main()
