#!/usr/bin/env python3
"""Check publication and replay on a tiny tree with simulated measurements."""
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import run
from test_qq_receipt import elf_header
from test_references import release_settings

class ReportTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.args = SimpleNamespace(work=work, variant="small", workers=1, cpus=[0],
                                    rounds=run.BLOCK, require_isolation=False)
        self.meta = work / "prepared.json"
        self.result = work / "results/small-w1.json"
        self.receipt = work / "results/small-w1.receipt.json"
        self.entry = work / "tree/small/file"
        self.timer = work / "timer"
        ref = work / "reference/small.manifest"
        for directory in (self.entry.parent, ref.parent, work / "bin/stripped"):
            directory.mkdir(parents=True)
        self.entry.write_bytes(b"x")
        ref.write_bytes(b"manifest")
        self.timer.write_bytes(b"timer")
        binaries = {}
        stripped = work / "bin" / "stripped"
        for name in run.BIN_NAMES:
            binary = work / "bin" / name
            binary.write_bytes(elf_header(62) if name == "qq" else name.encode())
            copy = stripped / name
            copy.write_text(name.upper())
            binaries[name] = dict(sha256=run.digest(binary), bytes=binary.stat().st_size, runtime_libraries={},
                                  build_ns=1, stripped_sha256=run.digest(copy), stripped_bytes=copy.stat().st_size)
        self.build_receipt = work / "qq.json"
        proof = dict(schema=1, compiler="test", target="native", release=True, source_sha256="0" * 64,
                     artifact_sha256=binaries["qq"]["sha256"], artifact_bytes=(work / "bin/qq").stat().st_size,
                     bounds_proved=1, bounds_retained=2, reachable_trust_count=8, reachable_extern_count=0,
                     backend_verified=False, verified_functions=0, verified_instructions=0,
                     verified_branches=0, verified_syscalls=0, verified_indirect_calls=0)
        self.build_receipt.write_text(json.dumps(proof))
        command = ["$QQ_BIN", "build", "--release", "$REPO/bench/apps/hash/hash.qq",
                   "--receipt", "$WORK/qq.json", "-o", "$WORK/bin/qq"]
        binaries["qq"].update(command=shlex.join(command), receipt_sha256=run.digest(self.build_receipt))
        for name in run.BIN_NAMES[1:]:
            binaries[name].update(release_settings(name, pinned=True))
        safety = dict.fromkeys(run.ROOT_CHECKS + run.GRAPH_COUNTS, 0)
        safety["reachable_trust_count"] = 8
        host = dict(cpu_model="test", system="test", os="Linux", machine="x86_64", runtime_settings_sha256="0" * 64,
                    tools={"go": {"name": "go", "sha256": "d" * 64}},
                    versions={"go": "go version go1.27.5 linux/amd64"})
        fixture = run.hash_report.tree_metadata(self.entry.parent)
        fixture.update(manifest_bytes=ref.stat().st_size, manifest_sha256=run.digest(ref))
        self.enterContext(patch.dict(run.EXPECTED, small={k: v for k, v in fixture.items() if k != "tree_sha256"}))
        self.info = dict(base="test", host=host, sources={}, binaries=binaries, timer_sha256=run.digest(self.timer),
                         qq_compiler=dict(version="qq test", sha256="test"), qq_safety=safety,
                         fixtures=dict(small=fixture), host_cpus=[0], prod_o200k={}, test_o200k=0,
                         qq_pretty_prod_o200k=0, tokenizer_version="test")
        self.meta.write_text(json.dumps(self.info))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(run.os, "sched_getaffinity", return_value={0}))
        self.enterContext(patch.object(run.os, "sched_setaffinity"))
        self.enterContext(patch.object(run.hash_isolation, "read_topology",
                                       lambda cpus: dict(siblings=[None] * len(cpus), clock_ticks=100)))
        self.enterContext(patch.object(run, "runtime_libraries", return_value={}))
        self.enterContext(patch.object(run, "host_info", return_value=host))
        self.enterContext(patch.object(run, "source_snapshot", return_value={}))
        self.run_binary = run.run_binary
        self.enterContext(patch.object(run, "run_binary", self.sample))
        self.enterContext(patch.object(run, "vmhwm", self.observe))
        self.enterContext(patch.dict(os.environ, QQ_BIN=""))

    def publish(self, dst):
        staged = dst.with_suffix(".tmp")
        staged.write_bytes(b"manifest")
        staged.chmod(0o600)
        staged.replace(dst)

    def observe(self, command, cwd, timeout, env=None, umask=-1):
        self.assertEqual(umask, run.MANIFEST_UMASK)
        self.assertEqual(cwd, self.args.work)
        self.assertEqual(command[1], Path("tree") / self.args.variant)
        self.assertFalse(command[2].is_absolute())
        self.publish(cwd / command[2])
        return subprocess.CompletedProcess(command, 0, b"", b""), 4096

    def sample(self, work, binary, root, dst, workers, mode, timeout, env=None, *, siblings=()):
        self.publish(dst)
        counters = dict(sibling_counters=None) if siblings else {}
        return dict(ns=1, rss_kib=65_532, minor_faults=0, input_blocks=0, **counters)

    def test_measure_records_mounts_and_preserves_results_on_remount(self):
        dev = self.entry.parent.stat().st_dev
        devices = {"input_root": f"{os.major(dev)}:{os.minor(dev)}"}

        def observe(command, cwd, timeout, env=None, umask=-1):
            dev = (cwd / command[2]).parent.stat().st_dev
            devices["output"] = f"{os.major(dev)}:{os.minor(dev)}"
            return self.observe(command, cwd, timeout, env, umask)

        with patch.object(run, "vmhwm", side_effect=observe):
            run.measure(self.args)
        saved, receipt = self.result.read_bytes(), self.receipt.read_bytes()
        data = json.loads(saved)
        storage = data["storage"]
        self.assertEqual(set(storage), set(devices))
        for role, mount in storage.items():
            self.assertEqual(mount["device"], devices[role])
            self.assertRegex(mount.get("super_options_sha256", ""), r"^[a-f0-9]{64}$")
        changed = dict(storage["output"], super_options_sha256="0" * 64)
        reads = [storage["input_root"], storage["output"], storage["input_root"], changed]
        with patch.object(run, "mount_identity", side_effect=reads):
            with self.assertRaisesRegex(ValueError, "mounts changed"):
                run.measure(self.args)
        with patch.object(run, "mount_identity", side_effect=AssertionError("offline replay")):
            run.report(self.args)
        self.assertEqual((saved, receipt), (self.result.read_bytes(), self.receipt.read_bytes()))

    def test_runtime_parallelism_is_pinned_for_warmups_and_timed_runs(self):
        inherited = {"GOMAXPROCS": "17", "BLOOD_THREADS": "19", "RUST_MIN_STACK": "33554432"}
        with (patch.dict(os.environ, inherited),
              patch.object(run, "vmhwm", side_effect=self.observe) as warmups,
              patch.object(run, "run_binary", side_effect=self.sample) as samples):
            run.measure(self.args)
            self.assertEqual({key: os.environ[key] for key in inherited}, inherited)
        rust_warmups = [call for call in warmups.call_args_list if call.args[0][0].name == "rust"]
        rust_samples = [call for call in samples.call_args_list if call.args[1].name == "rust"]
        self.assertEqual((len(rust_warmups), len(rust_samples)), (2, self.args.rounds * 2))
        for call in rust_warmups + rust_samples:
            self.assertTrue("RUST_MIN_STACK" not in call.kwargs["env"], "child inherited the stack override")
        settings = {"go": "GOMAXPROCS", "blood": "BLOOD_THREADS"}
        for name, key in settings.items():
            observed = [call for call in warmups.call_args_list if call.args[0][0].name == name]
            timed = [call for call in samples.call_args_list if call.args[1].name == name]
            self.assertEqual((len(observed), len(timed)), (2, self.args.rounds * 2))
            for call in observed + timed:
                self.assertEqual(call.kwargs.get("env", {}).get(key), "1")
        data = json.loads(self.result.read_bytes())
        self.assertEqual(data["thread_environment"], {**dict.fromkeys(settings.values(), "1"), "RUST_MIN_STACK": None})

    def test_memory_and_timing_use_the_same_work_relative_paths(self):
        def timer(argv, *, cwd, **kwargs):
            self.assertEqual(cwd, self.args.work)
            self.assertIn(argv[-5:], [call.args[0] for call in warmups.call_args_list])
            self.publish(cwd / argv[-3])
            counters = b"unavailable\n" if "--siblings" in argv else b""
            return subprocess.CompletedProcess(argv, 0, b"1 4096 0 0\n" + counters, b"")

        with (patch.object(run, "vmhwm", side_effect=self.observe) as warmups,
              patch.object(run, "run_binary", self.run_binary),
              patch.object(subprocess, "run", side_effect=timer) as launches):
            run.measure(self.args)
        self.assertEqual(launches.call_count, run.BLOCK * self.args.rounds)

    def test_invalid_vmhwm_rejects_before_timing(self):
        for peak in (None, 1, 65_535, 65_536):
            with self.subTest(peak=peak):
                def observe(*args, **kwargs):
                    done, _ = self.observe(*args, **kwargs)
                    return done, peak

                with (patch.object(run, "vmhwm", side_effect=observe),
                      patch.object(run, "run_binary", side_effect=AssertionError("timed sample started")),
                      self.assertRaisesRegex(ValueError, "invalid VmHWM")):
                    run.measure(self.args)
        self.assertFalse(self.result.exists())
        self.assertFalse(self.receipt.exists())

    def test_rejects_correct_manifest_bytes_with_wrong_permissions(self):
        def publish_public(work, binary, root, dst, workers, mode, timeout, env=None, *, siblings=()):
            sample = self.sample(work, binary, root, dst, workers, mode, timeout, env)
            dst.chmod(0o644)
            return sample

        with (patch.object(run, "run_binary", side_effect=publish_public),
              self.assertRaisesRegex(AssertionError, "incorrect manifest")):
            run.measure(self.args)
        self.assertFalse(self.result.exists())

    def test_qq_receipt_and_safety_must_match_before_sampling_or_replay(self):
        run.measure(self.args)
        qq = self.info["binaries"]["qq"]
        with patch.dict(qq, command=qq["command"] + " --unchecked"):
            self.meta.write_text(json.dumps(self.info))
            with self.assertRaisesRegex(ValueError, "qq build --release"):
                run.measure(self.args)
        with patch.dict(self.info["qq_safety"], root_unsafe_blocks=1):
            self.meta.write_text(json.dumps(self.info))
            with self.assertRaisesRegex(ValueError, "qq safety"):
                run.measure(self.args)
        self.meta.write_text(json.dumps(self.info))
        proof = json.loads(self.build_receipt.read_bytes())
        self.build_receipt.write_text(json.dumps(dict(proof, artifact_sha256="a" * 64)))
        with self.assertRaisesRegex(ValueError, "changed qq build receipt"):
            run.report(self.args)
        qq["receipt_sha256"] = run.digest(self.build_receipt)
        self.meta.write_text(json.dumps(self.info))
        with self.assertRaisesRegex(ValueError, "artifact digest"):
            run.measure(self.args)

    def test_openssl_replay_requires_both_modes_and_isolated_memory(self):
        self.info["group"] = "openssl"
        self.info["binaries"] = {key: self.info["binaries"][key] for key in ("qq", "c")}
        libs = self.info["binaries"]["c"]["runtime_libraries"]
        libs["libcrypto.so.3"] = {"sha256": "a" * 64, "bytes": 1234}
        self.meta.write_text(json.dumps(self.info))
        def libraries(path, *, cwd):
            self.assertEqual(cwd, self.args.work)
            return libs if path.name == "c" else {}

        with patch.object(run, "runtime_libraries", side_effect=libraries):
            self.args.rounds = 8
            with self.assertRaisesRegex(ValueError, "at least nine"):
                run.measure(self.args)
            self.args.rounds = None
            run.measure(self.args)
        with patch.object(run, "runtime_libraries", side_effect=AssertionError("replay inspected this host")):
            run.report(self.args)
        self.assertFalse(run.valid_library_records({"libcrypto.so.3": {"sha256": "a" * 64, "bytes": True}}))
        data = json.loads(self.result.read_bytes())
        self.assertEqual((data["rounds"], len(data["samples"])), (12, 48))
        del data["vmhwm_kib"]["c"]["--durable"]
        with self.assertRaisesRegex(ValueError, "VmHWM"):
            run.validate_sample_coverage(data)

    def test_rust_schedule_when_build_affinity_differs(self):
        self.info.update(group="rust", build_cpus=[1], host_cpus=[0, 1])
        self.info["binaries"] = {key: self.info["binaries"][key] for key in run.GROUPS["rust"]}
        self.meta.write_text(json.dumps(self.info))
        self.args.rounds = None
        run.measure(self.args)
        run.report(self.args)
        data = json.loads(self.result.read_bytes())
        self.assertEqual((data["cpus"], data["rounds"], len(data["samples"])), ([0], 12, 72))
        self.args.cpus = [1]
        with self.assertRaisesRegex(ValueError, "unavailable"):
            run.measure(self.args)

    def test_report_needs_results(self):
        with self.assertRaises(ValueError):
            run.report(self.args)

    def test_report_checks_original_tree(self):
        run.measure(self.args)
        run.report(self.args)
        self.entry.write_bytes(b"y")
        with self.assertRaises(ValueError):
            run.report(self.args)

    def test_worker_count_cannot_exceed_fixture_files(self):
        self.args.workers = 2
        self.args.cpus = self.info["host_cpus"] = [0, 1]
        self.meta.write_text(json.dumps(self.info))
        error = "fixture has too few regular files for 2 workers"
        with patch.object(run.os, "sched_getaffinity", return_value={0, 1}):
            with patch.object(run, "run_binary", side_effect=AssertionError("warmup started")):
                with self.assertRaisesRegex(ValueError, error):
                    run.measure(self.args)
            self.assertFalse(self.result.parent.exists())
            with patch.object(run, "check_worker_count"):
                run.measure(self.args)
        with self.assertRaisesRegex(ValueError, error):
            run.report(self.args)

    def test_report_rejects_sample_edit_without_receipt_update(self):
        run.measure(self.args)
        data = json.loads(self.result.read_bytes())
        data["samples"][0]["ns"] += 1
        self.result.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "receipt mismatch"):
            run.report(self.args)

    def test_report_requires_a_receipt_for_every_result(self):
        run.measure(self.args)
        self.receipt.unlink()
        with self.assertRaisesRegex(ValueError, "do not match"):
            run.report(self.args)

    def test_report_rejects_host_and_cpu_edits_without_receipt_update(self):
        run.measure(self.args)
        original = self.result.read_bytes()
        for key, value in (("host", {"cpu_model": "fabricated", "system": "fabricated"}),
                           ("cpus", [999])):
            with self.subTest(key=key):
                data = json.loads(original)
                data[key] = value
                self.result.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "receipt mismatch"):
                    run.report(self.args)
        self.result.write_bytes(original)

    def test_measure_rejects_runtime_change_since_prepare(self):
        changed = dict(self.info["host"], runtime_settings_sha256="a" * 64)
        with patch.object(run, "host_info", return_value=changed), self.assertRaisesRegex(
                ValueError, "runtime settings changed"):
            run.measure(self.args)

    def test_report_rejects_symlinked_results_directory(self):
        run.measure(self.args)
        results = self.args.work / "results"
        saved = self.args.work / "results-saved"
        results.rename(saved)
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        results.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "real directory"):
            run.report(self.args)

    def test_report_rejects_symlinked_result_and_receipt_files(self):
        run.measure(self.args)
        for path in (self.result, self.receipt):
            with self.subTest(path=path.name):
                saved = path.with_name(path.name + ".saved")
                path.rename(saved)
                path.symlink_to(saved)
                with self.assertRaisesRegex(ValueError, "regular file"):
                    run.report(self.args)
                path.unlink()
                saved.rename(path)

    def test_report_rejects_fifo_without_blocking(self):
        run.measure(self.args)
        self.result.unlink()
        os.mkfifo(self.result)
        code = ("import sys, hash_report\nfrom pathlib import Path\n"
                "try:\n hash_report.read_reports(Path(sys.argv[1]))\n"
                "except ValueError:\n raise SystemExit(0)\nraise SystemExit(1)\n")
        done = subprocess.run([sys.executable, "-c", code, str(self.args.work)], cwd=run.HERE,
                              capture_output=True, text=True, timeout=2)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_write_rejects_directories_named_as_result_or_receipt(self):
        report = dict(variant="small", workers=1, samples=[])
        names = (self.result.name, self.receipt.name)
        for name, other_name in (names, names[::-1]):
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=self.args.work) as tmp:
                work = Path(tmp)
                directory = work / "results"
                blocked = directory / name
                blocked.mkdir(parents=True)
                marker = blocked / "keep"
                marker.write_bytes(b"directory contents")
                other = directory / other_name
                other.write_bytes(b"previous file")
                with self.assertRaisesRegex(ValueError, "result path is not a regular file") as error:
                    run.hash_report.write_report(work, report)
                self.assertIn(name, str(error.exception))
                self.assertEqual(marker.read_bytes(), b"directory contents")
                self.assertEqual(list(blocked.iterdir()), [marker])
                self.assertEqual(other.read_bytes(), b"previous file")
                self.assertCountEqual(directory.iterdir(), [blocked, other])

    def test_report_rejects_fixture_mode_and_mtime_changes(self):
        run.measure(self.args)
        original_mode = self.entry.stat().st_mode & 0o777
        self.entry.chmod(original_mode ^ 0o100)
        with self.assertRaisesRegex(ValueError, "input tree changed"):
            run.report(self.args)
        self.entry.chmod(original_mode)
        info = self.entry.stat()
        os.utime(self.entry, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        with self.assertRaisesRegex(ValueError, "input tree changed"):
            run.report(self.args)

    def test_matching_incomplete_binary_maps(self):
        run.measure(self.args)
        data = json.loads(self.result.read_bytes())
        del self.info["binaries"]["qq"], data["binary_sha256"]["qq"]
        (self.args.work / "bin/qq").unlink()
        self.meta.write_text(json.dumps(self.info))
        data["prepared_sha256"] = run.digest(self.meta)
        self.result.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            run.report(self.args)

    def test_report_rejects_changed_or_missing_stripped_binary(self):
        run.measure(self.args)
        run.report(self.args)
        path = self.args.work / "bin" / "stripped" / "rust"
        original = path.read_bytes()
        for replacement in (original.lower(), None):
            with self.subTest(replacement=replacement):
                if replacement is None:
                    path.unlink()
                else:
                    path.write_bytes(replacement)
                with self.assertRaisesRegex(ValueError, "changed reference executable.*stripped/rust"):
                    run.report(self.args)

    def test_measure_rejects_incorrect_sizes_before_warmup(self):
        row = self.info["binaries"]["rust"]
        for field in ("bytes", "stripped_bytes"):
            with self.subTest(field=field), patch.dict(row, {field: row[field] + 1}):
                self.meta.write_text(json.dumps(self.info))
                with (patch.object(run, "run_binary", side_effect=AssertionError("warmup started")),
                      self.assertRaisesRegex(ValueError, "changed reference executable.*rust")):
                    run.measure(self.args)

    def check_preserved(self, sample, reason):
        self.result.parent.mkdir()
        self.result.write_bytes(b"previous")
        self.receipt.write_bytes(b"previous receipt")
        with patch.object(run, "run_binary", sample), self.assertRaisesRegex(ValueError, reason):
            run.measure(self.args)
        self.assertEqual(self.result.read_bytes(), b"previous")
        self.assertEqual(self.receipt.read_bytes(), b"previous receipt")

    def test_timer_change_during_measurement_preserves_previous_result(self):
        def change_timer(*args, **kwargs):
            if self.timer.read_bytes() == b"timer":
                self.timer.write_bytes(b"changed")
            return self.sample(*args, **kwargs)

        self.check_preserved(change_timer, "source or timer changed")

    def test_mask_change_after_timing_preserves_results(self):
        def move(*args, **kwargs):
            mask.return_value = {0, 1}
            return self.sample(*args, **kwargs)

        with patch.object(os, "sched_getaffinity", return_value={0}) as mask:
            self.check_preserved(move, "CPU affinity changed")

    def test_tree_change_during_measurement_preserves_results(self):
        def change_tree(*args, **kwargs):
            self.entry.write_bytes(b"y")
            return self.sample(*args, **kwargs)

        self.check_preserved(change_tree, "input tree changed")

    def test_mtime_change_during_measurement_preserves_results(self):
        def change_mtime(*args, **kwargs):
            info = self.entry.stat()
            os.utime(self.entry, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
            return self.sample(*args, **kwargs)

        self.check_preserved(change_mtime, "input tree changed")

    def test_receipt_publish_failure_restores_previous_pair(self):
        run.measure(self.args)
        old_result = self.result.read_bytes()
        old_receipt = self.receipt.read_bytes()
        replace = os.replace

        def fail_new_receipt(src, dst, **kwargs):
            if dst == self.receipt.name and str(src).endswith(".tmp"):
                raise OSError("injected receipt rename failure")
            return replace(src, dst, **kwargs)

        with patch.object(run.hash_report.os, "replace", side_effect=fail_new_receipt):
            with self.assertRaisesRegex(OSError, "receipt rename failure"):
                run.measure(self.args)
        self.assertEqual(self.result.read_bytes(), old_result)
        self.assertEqual(self.receipt.read_bytes(), old_receipt)

    def test_rollback_failure_is_reported_and_keeps_backup(self):
        run.measure(self.args)
        old_result = self.result.read_bytes()
        old_receipt = self.receipt.read_bytes()
        replace = os.replace

        def fail_publish_and_restore(src, dst, **kwargs):
            if dst == self.receipt.name and str(src).endswith(".tmp"):
                raise OSError("injected receipt rename failure")
            if dst == self.receipt.name and str(src).endswith(".bak"):
                raise OSError("injected receipt restore failure")
            return replace(src, dst, **kwargs)

        with patch.object(run.hash_report.os, "replace", side_effect=fail_publish_and_restore):
            with self.assertRaisesRegex(OSError, "rollback failed for 1 path"):
                run.measure(self.args)
        self.assertEqual(self.result.read_bytes(), old_result)
        self.assertFalse(self.receipt.exists())
        backups = list(self.receipt.parent.glob("." + self.receipt.name + ".*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), old_receipt)
        with self.assertRaisesRegex(ValueError, "result and receipt files do not match"):
            run.hash_report.read_reports(self.args.work)

    def test_short_sample_list_rejected_before_schedule_allocation(self):
        run.measure(self.args)
        data = json.loads(self.result.read_bytes())
        data["samples"].pop()
        with patch.object(run, "schedule", side_effect=AssertionError), self.assertRaises(ValueError):
            run.validate_sample_coverage(data)


if __name__ == "__main__":
    unittest.main()
