#!/usr/bin/env python3
"""Bounded Linux x64 regression suites for both compiler generations."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
import hashlib
from heapq import heapreplace
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import tempfile
import time

from ci_registry import DIGEST_TARGETS, Registry
from safety_cfg_issue41 import CASES as ISSUE41_CASES
from seed_fixture import seed_copy
from torture_output import run_cmd

ROOT = Path(__file__).resolve().parents[1]
OWNERSHIP = ("tests/qq/owned_fn.qq", "tests/qq/packed_index.qq",
             "tests/qq/container_swap_before_drop.qq", "tests/qq/shared_chan.qq", "tests/qq/threading.qq")
CLANG_SENSITIVE = frozenset(("test_clang_plan", "test_pkg_config_fallback", "test_pkg_link",
                             "test_sqlite_binding", "test_stage0_link_args"))


def expected_test_cases(paths: tuple[str, ...]) -> Counter[tuple[str, str]]:
    return Counter((path, name) for path in paths
                   for name in re.findall(r'^test\s+"([^"]+)"', (ROOT / path).read_text(), re.MULTILINE))


def check_test_cases(name: str, out: str, expected: Counter[tuple[str, str]], *,
                     stage0: bool = False) -> list[tuple[str, str]]:
    if stage0:
        rows = [json.loads(line) for line in out.splitlines() if line.strip()]
        if len(rows) == 1 and "cases" in rows[0]:
            summary, cases, key = rows[0], rows[0]["cases"], "name"
        elif rows and rows[-1].get("summary") is True:
            summary, cases, key = rows[-1], rows[:-1], "test"
        else:
            raise ValueError(f"{name} has unsupported JSON output: {out}")
    else:
        summary = json.loads(out)
        cases = summary["cases"]
        key = "name"
    passed = [(case["file"], case[key]) for case in cases
              if case.get("ok") is True and not case.get("skipped")]
    if not (Counter(passed) == expected and not summary.get("skipped") and summary["failed"] == 0
            and summary["total"] == summary["passed"] == len(cases) == sum(expected.values())):
        raise ValueError(f"incomplete {name}: {out}")
    return passed


def check_keywords(text: str, qq: str, qqc: str, tmp: Path, settings: dict[str, str]) -> int:
    section = text.partition("## Reserved vs Contextual Keywords")[2].partition("\n## ")[0]
    line = next((s for s in section.splitlines() if s.startswith("- **Reserved keywords")), "")
    reserved = re.findall(r"`(\w+)`", line)
    count = re.search(r"\b(\d+) reserved words\b", line)
    if not count or int(count[1]) != len(set(reserved)) or len(reserved) != len(set(reserved)):
        raise ValueError(f"STABILITY.md reserved keyword count: {line}")

    # Include guarded lexer arms too. Ask both parsers which names are legal outside their context.
    lexer = (ROOT / "src/lexer/token.rs").read_text(encoding="utf-8")
    candidates = set(re.findall(r'"(\w+)"(?: if .+)? => TokKind::', lexer))
    contextual = set(re.findall(r"`(\w+)`", section.partition("**Contextual keywords")[2]))
    unlisted = candidates - set(reserved) - contextual
    if not candidates or unlisted:
        raise ValueError(f"STABILITY.md does not classify all lexer words: {unlisted}")
    words = sorted(candidates | set(reserved))
    fields = {i: f"struct K{i}: " for i in range(1, len(words) + 1)}
    source = tmp / "keywords.qq"
    source.write_text("".join(f"{prefix}{words[i-1]} uint\n" for i, prefix in fields.items()), encoding="utf-8")
    for compiler in (qq, qqc):
        rc, out, err, expired = run_cmd([compiler, "check", "--json", str(source)], 15, ROOT, settings)
        if expired or rc != 1 or err:
            raise ValueError(f"{compiler} keyword probe: {rc=} {err}")
        rejected = []
        for row in json.loads(out)["errors"]:
            prefix = fields.get(row["line"])
            if not prefix or row["code"] != "E011" or row["col"] != len(prefix) + 1:
                raise ValueError(f"{compiler} unexpected field diagnostic: {row}")
            rejected.append(words[row["line"] - 1])
        if sorted(rejected) != sorted(reserved):
            raise ValueError(f"{compiler} reserved keywords differ from STABILITY.md: {set(rejected) ^ set(reserved)}")
    return len(reserved)


def check_inventory(qq: str, qqc: str, tmp: Path, settings: dict[str, str]) -> str:
    def query(*args):
        rc, out, err, expired = run_cmd([qq, *args, "--json"], 30, ROOT, settings)
        if expired or rc or err:
            raise ValueError(f"qq {args[0]} inventory: {rc=} {err}")
        return json.loads(out)

    paths = sorted(p for p in (ROOT / "std").glob("*.qq") if not p.name.startswith("_"))
    modules = {p.stem for p in paths}
    text = (ROOT / "STABILITY.md").read_text(encoding="utf-8")
    section = text.partition("## Standard Library Module Status\n")[2].partition("\n## ")[0]
    # Only the Modules column counts. Mentions in prose do not classify a module.
    entries = []
    for row in section.splitlines():
        if row.startswith("| `"):
            _, tier, names, _ = row.split("|", 3)
            entries.extend((tier.strip(), name) for name in re.findall(r"`([^`]+)`", names))
    listed = Counter(name for _, name in entries)
    missing = sorted(modules - listed.keys())
    extra = sorted(listed.keys() - modules)
    duplicates = sorted(name for name, count in listed.items() if count > 1)
    if not modules or missing or extra or duplicates:
        raise ValueError(f"STABILITY.md inventory: {missing=}, {extra=}, {duplicates=}")
    public = Counter(name for tier, name in entries if tier != "`Internal`")
    sigs = query("sigs", "--pub", "--no-deps", *map(str, paths))["modules"]
    if Counter(row["name"] for row in sigs) != listed:
        raise ValueError("qq sigs must account for each std file once")
    # A module with no public declarations has only a name in the signature index.
    for cmd, rows in (("sigs", [row for row in sigs if row.keys() != {"name"}]), ("std", query("std"))):
        actual = Counter(row["name"] for row in rows)
        if actual != public:
            raise ValueError(f"qq {cmd} vs STABILITY.md: missing={public - actual}, extra={actual - public}")
    keywords = check_keywords(text, qq, qqc, tmp, settings)
    return f"{len(modules)} std modules classified, {len(public)} public, {keywords} reserved keywords"


def check_soundness(report: Path) -> None:
    # Two broken drivers can agree on every rejection without testing a program.
    counts = json.loads(report.read_text())
    if (counts["total"] != 100 or counts["both_ok"] + counts["both_err"] != counts["total"]
            or not 0 < counts["runtime_tested"] == counts["both_ok"]
            or any(counts[k] for k in ("s0_only_ok", "sh_only_ok", "code_mismatch",
                                       "compiler_crashes", "soundness_hits"))):
        raise ValueError(f"incomplete soundness run or checker disagreement: {counts}")


def verify_marks(qq: str, qqc: str, settings: dict[str, str]) -> str:
    t0 = time.monotonic()
    fixtures = ("selfhost/tests/verify_marks.qq", "selfhost/tests/x64_duplicate_bounds.qq")
    declared = expected_test_cases(fixtures)
    if {path for path, _ in declared} != set(fixtures):
        raise ValueError("missing standalone compiler tests")
    source = "selfhost/tests/ci/compiler_records.qq"
    expected = Counter((source, name) for _, name in declared.elements())
    if any(count != 1 for count in expected.values()) or expected_test_cases((source,)) != expected:
        raise ValueError("shared compiler tests must match the standalone test names exactly")
    reports = {}
    for name, compiler in (("Stage 0", qqc), ("Selfhost", qq)):
        cmd = [compiler, "test", "--json", "-t", "interp", source]
        rc, out, err, expired = run_cmd(cmd, 120, ROOT, settings)
        if expired or rc:
            status = "timeout" if expired else f"exit {rc}"
            raise ValueError(f"{name} verify_marks {status}\n{out}{err}")
        reports[name] = check_test_cases(f"{name} verify_marks", out, expected, stage0=name == "Stage 0")
    if reports["Stage 0"] != reports["Selfhost"]:
        raise ValueError(f"Stage 0/Selfhost compiler record parity mismatch\n{reports}")
    return f"{len(reports['Stage 0'])} Stage 0/Selfhost compiler tests match in {time.monotonic() - t0:.2f}s"


def parse_shard(value: str) -> tuple[int, int]:
    if re.fullmatch(r"[1-9][0-9]*/[1-9][0-9]*", value):
        index, count = map(int, value.split("/"))
        if index <= count:
            return index, count
    raise argparse.ArgumentTypeError("expected K/N with 1 <= K <= N")


# Coarse Linux x64 wall times from the regression gate. Group long suites by
# ten-second intervals. Use the family median for a new compiler batch.
SUITE_SECONDS = {
    "test_pkg_effects": 100, "test_shared_mirv2_bridge_float": 90, "test_shared_mirv2_bridge_formal": 90,
    "test_shared_mirv2_bridge_loop": 90, "test_shared_mirv2_bridge_method": 90, "test_verify_programs": 90,
    "check_core_slots": 80, "safety_cfg_parity": 80, "test_shared_mir_a64_compare": 80,
    "test_shared_mir_a64_extract": 80, "test_shared_mir_bce_prefix": 80, "test_shared_mirv2_bridge_array": 80,
    "test_shared_mirv2_bridge_boundary": 80, "test_shared_mirv2_bridge_mutable": 80,
    "test_shared_mirv2_bridge_options": 80, "test_win_c11_process": 80, "test_scfg_cutover_c11": 70,
    "test_scfg_cutover_imports": 70, "test_shared_a64_asm_range": 70, "test_shared_mir": 70,
    "test_shared_mir_a64_complement": 70, "test_shared_mirv2_a64": 70, "test_shared_mirv2_a64_sources": 70,
    "test_shared_mirv2_bridge_borrow": 70, "test_shared_mirv2_bridge_function": 70,
    "test_shared_mirv2_bridge_match": 70, "test_verify_mc_thumb_stack": 70, "verify_output_a64": 70,
    "test_err_alias_sites": 60, "test_mod_cache_bundle": 60, "test_mod_cache_reset": 60, "test_scfg_vector_index": 60,
    "test_shared_mir_bce": 60, "test_shared_mir_typed_abi": 60, "verify_output_a64_dev": 60, "verify_output_x64": 60,
    "verify_output_x64_dev": 60, "test_callable_contracts": 50, "test_compiler_drivers_0": 50,
    "test_scfg_cutover_mir": 50, "test_scfg_scalar_fields": 50, "test_shared_mir_bce_registration": 50,
    "test_tcp_deadline_window": 50, "verify_marks": 50, "fuzz_tier3_parsers": 40, "test_compiler_drivers_1": 40,
    "test_qqlite_checkpoint": 40, "test_qqlite_durability": 40, "test_scfg_stdlib_cutover_1": 40,
    "test_scfg_stdlib_cutover_2": 40, "test_scfg_stdlib_cutover_4": 40, "test_scoped_capture_cleanup": 40,
    "test_win_c11_file_pos": 40, "test_win_c11_positioned_io": 40, "verify_output_rv64": 40,
    "verify_output_rv64_dev": 40, "fuzz_soundness": 30, "test_compiler_drivers_2": 30, "test_compiler_drivers_4": 30,
    "test_core_unsafe": 30, "test_diag_borrow_timeline": 30, "test_dx_send_fields": 30, "test_effect_guards": 30,
    "test_mirv2_c11_arrays": 30, "test_mirv2_c11_arrays_release": 30, "test_mod_cache_bundle_build": 30,
    "test_mod_cache_c_generated": 30, "test_pkg_mvs": 30, "test_qqlite_linux": 30, "test_reactor": 30,
    "test_scfg_e132_fields": 30, "test_scfg_stdlib_cutover_3": 30, "test_stdlib_inline": 30, "test_thumbv7em_raw": 30,
    "test_verify_stdlib": 30, "test_win_argv_dbcs": 30, "check_core_slots_qq": 20, "fuzz_wave2b_proto": 20,
    "safety_matrix_owner_drops": 20, "test_compiler_drivers_3": 20, "test_diag_take_sdk": 20,
    "test_e134_binding_diagnostics": 20, "test_fs_traversal": 20, "test_gzip_streaming_stage0": 20,
    "test_hash_windows": 20, "test_http_tls_fixtures": 20, "test_issue52_opt_temp_drop": 20, "test_mir_abi": 20,
    "test_mir_native_arg_homes": 20, "test_mod_cache_c_library": 20, "test_mod_cache_x64_image": 20,
    "test_pkg_audit_completeness": 20, "test_poll_fds": 20, "test_qqlite_corruption": 20, "test_qqlite_pages": 20,
    "test_scfg_temp_receiver": 20, "test_serde_binary_types": 20, "test_sqlite_binding": 20,
    "test_tls_native_parity": 20, "test_win_c11_mkdir": 20, "test_win_extended_staging": 20,
    "test_win_read_dir_dbcs": 20, "test_win_realpath_dbcs": 20,
}


def select_shard(names, index: int, count: int) -> deque[str]:
    # Plan longest-first against the same table on every runner, including
    # unavailable tools. Filtering before placement could move a suite between
    # shards and skip it entirely. Short and new suites keep their stable hash.
    loads = [(0, i) for i in range(1, count + 1)]
    assigned = {}
    for name in sorted(SUITE_SECONDS, key=lambda n: (-SUITE_SECONDS[n], n)):
        load, shard = loads[0]
        heapreplace(loads, (load + SUITE_SECONDS[name], shard))
        assigned[name] = shard

    def owner(name):
        if name in assigned:
            return assigned[name]
        return 1 + int.from_bytes(hashlib.sha256(name.encode()).digest(), "big") % count

    return deque(name for name in names if owner(name) == index)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--jobs", type=int, default=6, help="number of concurrent regression suites")
    parser.add_argument("--shard", type=parse_shard, metavar="K/N",
                        help="run part K of N by suite name, starting at 1 (default: all suites)")
    parser.add_argument("--max-failures", type=int, default=0,
                        help="stop starting suites after N failures and finish active suites (0 runs all)")
    args = parser.parse_args()
    if args.max_failures < 0:
        parser.error("--max-failures cannot be negative")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if sys.platform != "linux" or platform.machine() != "x86_64":
        parser.error("requires Linux x86_64")
    qq, qqc = str(args.qq.resolve()), str(args.qqc.resolve())
    for tool in (qq, qqc, "node", "clang", "qemu-aarch64", "qemu-riscv64"):
        if not shutil.which(tool):
            parser.error(f"required tool missing: {tool}")
    # Several standalone probes use Python assertions. Never inherit -O in their processes.
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), PYTHONOPTIMIZE="0")
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="qq_regressions_") as td:
        tmp = Path(td)
        qqc = str(seed_copy(tmp, Path(qqc)))
        rc, _, err, expired = run_cmd([qqc, "find", "--help"], 10, ROOT, settings)
        if expired or rc != 2 or "implemented in pure qq" not in err:
            raise ValueError(f"expected an isolated Stage 0 compiler: {err}")
        registry = Registry(qq, qqc, tmp)
        sanitized = tmp / "ownership.json"
        expected = expected_test_cases(OWNERSHIP)
        expected_total = sum(expected.values())
        if {path for path, _ in expected} != set(OWNERSHIP):
            raise ValueError("missing inline ownership tests")
        alias = tmp / "alias"
        (tmp / "real").mkdir()
        alias.symlink_to("real", target_is_directory=True)
        jobs = {}
        jobs["ownership_diff"] = [qq, "test", "--diff", "--json", "--release", "-t",
                                   "x86_64-linux", *OWNERSHIP]
        jobs["ownership_interp"] = [qq, "test", "--json", "--release", "-t", "interp", *OWNERSHIP]
        jobs["ownership_sanitizers"] = [
            sys.executable, "bench/torture_sanitizers.py", *registry.both, "--suite", "examples",
            "--examples-filter", ",".join(OWNERSHIP), "--no-batch", "-j", "2",
            "--json-out", str(sanitized),
        ]
        jobs["safety_matrix_owner_drops"] = [
            sys.executable, "bench/safety_matrix.py", "--both", "--owner-drop-regressions",
            "--qq", qqc, "--selfhost", qq,
        ]
        for part in ("parser_lexer", "sema_mono_const", "agent_cli"):
            jobs[part] = [sys.executable, "bench/torture_frontend.py", *registry.pair, "--suite", part]
        jobs["guide"] = [sys.executable, "scripts/sync_guide.py", *registry.sh]
        jobs["http_framing"] = [qq, "test", "--diff", "--json", "--release", "-t",
                                "x86_64-linux", "tests/qq/http_framing.qq"]
        jobs["TMPDIR alias"] = [qq, "test", "--json", "-t", "wasm32", "--release", "tests/qq/fs_module.qq"]
        registry.discover(jobs)
        # These suites exercise host compiler and linker selection.
        uncached = dict(settings, QQ_CLANG_CACHE="0")

        def run(name, cmd):
            env = uncached if name in CLANG_SENSITIVE else settings
            if name == "TMPDIR alias":
                env = dict(env, TMPDIR=str(alias))
            t0 = time.monotonic()
            rc, out, err, expired = run_cmd(cmd, 120, ROOT, env)
            if expired or rc:
                status = "timeout" if expired else f"exit {rc}"
                raise ValueError(f"{status}\n{out}{err}")
            if name in registry.variants:
                registry.variants[name].check()
            elif name == "fuzz_soundness":
                check_soundness(registry.report)
            elif name == "safety_cfg_parity":
                result = json.loads(out)
                missing = ISSUE41_CASES.keys() - set(result["cases"])
                if not result["ok"] or not ISSUE41_CASES or missing:
                    raise ValueError(f"incomplete SCFG parity report: {sorted(missing)}")
            elif name == "test_extern_pod":
                passes = [line for line in out.splitlines() if line.startswith("PASS ")]
                if len(passes) != 2 or any(line.startswith("SKIP ") for line in (out + "\n" + err).splitlines()):
                    raise ValueError(f"incomplete Stage 0/Selfhost extern POD coverage: {out}{err}")
            elif name in ("ownership_diff", "ownership_interp"):
                check_test_cases(name, out, expected)
            elif name == "ownership_sanitizers":
                data = json.loads(sanitized.read_text())
                runs = 2 * len(OWNERSHIP)
                if not (data["total_runs"] == data["passed_runs"] == runs and not data["failed_runs"]
                        and data["total_subtests"] == 2 * expected_total and not data["findings"]):
                    raise ValueError(f"incomplete ownership sanitizer run: {data}")
            elif name == "TMPDIR alias":
                result = json.loads(out)
                if not (result["total"] == result["passed"] > 0 and result["failed"] == 0):
                    raise ValueError(f"expected nonempty test run: {out}")
            elif name == "crypto_oracle":
                if json.loads(out)["executed_targets"] != DIGEST_TARGETS.split(","):
                    raise ValueError(f"incomplete digest target coverage: {out}")
            elif name == "test_fs_at_setgid":
                lines = [line for line in out.splitlines() if line.startswith("PASS test_fs_at_setgid:")]
                required = {"interp", "native", "x86_64-linux", "aarch64-linux", "riscv64-linux",
                            "stage0-interp", "stage0-native"}
                reported = set(lines[0].partition(":")[2].strip().split(", ")) if len(lines) == 1 else set()
                if not required <= reported:
                    raise ValueError(f"incomplete setgid target coverage: {out}")
            skips = "".join("\n" + line for line in (out + "\n" + err).splitlines() if line.startswith("SKIP "))
            # Archive and SQLite probes can skip a subtest and still print PASS.
            if name in ("test_stage0_link_args", "test_pkg_link", "test_sqlite_binding"):
                if skips or not any(line.startswith("PASS ") for line in out.splitlines()):
                    raise ValueError(f"incomplete native link coverage: {out}{err}")
            return f"{time.monotonic() - t0:.2f}s{skips}"

        def examples():
            t0 = time.monotonic()
            # Git wildcards span subdirectories. Require both sets and skip local benchmark output.
            cmd = ["git", "ls-files", "-z", "--error-unmatch", "--", "examples/*.qq", "bench/*.qq"]
            rc, out, err, expired = run_cmd(cmd, 15, ROOT, settings)
            if expired or rc or not out:
                raise ValueError(f"cannot list examples and benchmarks: {err}")
            paths = {p: p for p in out.rstrip("\0").split("\0")}
            guide_docs = {}
            for doc in ("README.md", "ai.txt", "llms.txt", "skills/qq/SKILL.md"):
                text = (ROOT / doc).read_text(encoding="utf-8")
                blocks = re.findall(r"(?ms)^```qq[ \t]*\n(.*?)^```[ \t]*$", text)
                if not blocks or not all(block.strip() for block in blocks):
                    raise ValueError(f"{doc}: missing or empty qq example")
                for i, block in enumerate(blocks, 1):
                    path = tmp / f"{Path(doc).stem}-{i}.qq"
                    path.write_text(block, encoding="utf-8")
                    paths[f"{doc} block {i}"] = str(path)
                    guide_docs[str(path)] = doc

            def check(path):
                cmd = [qq, "check", "--json", "--warn-leaks", path]
                rc, out, err, expired = run_cmd(cmd, 120, ROOT, settings)
                # A warning alone leaves the compiler exit status at zero.
                result = json.loads(out) if not expired and not rc else {}
                if expired or rc or err or result.get("ok") is not True or result.get("warnings"):
                    status = "timeout" if expired else f"exit {rc}" if rc else "unexpected diagnostics"
                    raise ValueError(f"{status}\n{out}{err}")

            with ThreadPoolExecutor(2) as pool:
                checks = {name: pool.submit(check, path) for name, path in paths.items()}
                errors = [f"{p}: {error}" for p, f in checks.items() if (error := f.exception())]
            if errors:
                raise ValueError("\n".join(errors))
            # A false assertion passes the leak check. Run the fenced tests as one batch.
            declared = expected_test_cases(tuple(guide_docs))
            missing = set(guide_docs.values()) - {guide_docs[path] for path, _ in declared}
            if missing:
                raise ValueError(f"missing guide tests in {sorted(missing)}")
            cmd = [qq, "test", "--json", "-t", "interp", *guide_docs]
            rc, out, err, expired = run_cmd(cmd, 120, ROOT, settings)
            if expired or rc:
                status = "timeout" if expired else f"exit {rc}"
                raise ValueError(f"guide tests {status}\n{out}{err}")
            passed = check_test_cases("guide tests", out, declared)
            return f"{len(paths)} files, {len(passed)} guide tests in {time.monotonic() - t0:.2f}s"

        def fuzz_binary_selection():
            missing = tmp / "missing-qq"
            runners = ("fuzz_tier3_parsers.py", "fuzz_wave2b_proto.py")
            for script in runners:
                cmd = [sys.executable, str(ROOT / "bench" / script),
                       "--qq", str(missing), "--quick"]
                rc, out, err, expired = run_cmd(cmd, 15, ROOT, settings)
                if expired or rc != 2 or str(missing) not in err:
                    raise ValueError(f"{script} did not reject missing --qq path\n{out}{err}")
            return f"{len(runners)} runners reject missing --qq paths"

        passed = failures = 0
        with ThreadPoolExecutor(args.jobs) as pool:
            # Start the longest suites before short jobs fill the queue.
            heavy_first = ("test_verify_programs", "test_tcp_deadline_window", "test_scfg_cutover_imports",
                           "test_thumbv7em_raw", "verify_output",
                           *sorted(name for name in jobs if name.startswith("test_shared_mirv2_")),
                           "test_shared_mir", "fuzz_tier3_parsers", "safety_cfg_parity",
                           "test_err_alias_sites", "diff_fuzz", "fuzz_soundness",
                           "test_x64_duplicate_bounds", "test_roots", "test_stdin_link",
                           "lsp_refs_workspace",
                           "verify_marks", "fuzz_wave2b_proto", "test_process_capture", "test_tls_webpki",
                           "test_fs_traversal", "test_fs_exec_modes", "test_kv_recovery", "crypto_oracle",
                           "test_pkg_audit_completeness", "test_scfg_projection_loans", "test_lsp_incremental",
                           "safety_matrix_owner_drops")
            priority = {name: i for i, name in enumerate(heavy_first)}
            if "check_core_slots" in jobs:
                priority["check_core_slots"] = -1
            for name, variant in registry.variants.items():
                if variant.script in priority:
                    priority.setdefault(name, priority[variant.script])
            missing = priority.keys() - jobs.keys() - {"verify_marks"}
            if missing:
                raise ValueError(f"missing priority suites: {sorted(missing)}")
            tasks = {name: partial(run, name, cmd) for name, cmd in jobs.items()}
            tasks["verify_marks"] = partial(verify_marks, qq, qqc, settings)
            ready = deque(sorted(tasks, key=lambda name: (name not in priority, priority.get(name, 0), name)))
            extra = {
                "examples": examples,
                "STABILITY": partial(check_inventory, qq, qqc, tmp, settings),
                "fuzz_binary_selection": fuzz_binary_selection,
            }
            if duplicate := jobs.keys() & (extra.keys() | {"verify_marks"}):
                raise ValueError(f"duplicate suites: {sorted(duplicate)}")
            ready.extend(extra)
            tasks.update(extra)
            if args.shard:
                index, count = args.shard
                if count > len(tasks):
                    parser.error(f"--shard count exceeds {len(tasks)} suites")
                if count > 1:
                    ready = select_shard(sorted(ready, key=lambda n: -SUITE_SECONDS.get(n, 0)), index, count)
                if not ready:
                    parser.error(f"--shard {index}/{count} selects no suites")
                print(f"Shard {index}/{count}: {len(ready)} of {len(tasks)} suites", flush=True)
            selected = len(ready)

            # Keep the queue outside the executor so shutdown only waits for active suites.
            active = {}
            while True:
                # Affinity can shrink or grow after launch. Let active suites finish.
                try:
                    limit = min(args.jobs, len(os.sched_getaffinity(0)))
                except (AttributeError, OSError):
                    limit = args.jobs
                while ready and (not args.max_failures or failures < args.max_failures):
                    if len(active) >= limit:
                        break
                    # Another suite can finish while we report the previous results.
                    if args.max_failures and any(job.done() for job in active.values()):
                        break
                    name = ready.popleft()
                    active[name] = pool.submit(tasks[name])
                if not active:
                    break
                done, _ = wait(active.values(), return_when=FIRST_COMPLETED)
                for name, future in list(active.items()):
                    if future not in done:
                        continue
                    del active[name]
                    try:
                        result = future.result()
                    except Exception as error:
                        print(f"FAIL {name} [{type(error).__name__}] {error}", file=sys.stderr, flush=True)
                        failures += 1
                    else:
                        print(f"PASS {name} {result}", flush=True)
                        passed += 1
    if ready:
        print(f"Stopped at --max-failures {args.max_failures}, {len(ready)} suites not run", file=sys.stderr)
    print(f"Regression gate: {passed}/{selected} passed in {time.monotonic() - start:.2f}s")
    return int(passed != selected)


if __name__ == "__main__":
    raise SystemExit(main())
