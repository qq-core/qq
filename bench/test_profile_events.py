"""Verify C11 event capture without an OS sampler."""
import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qq_profile import build, compare, events, report
from test_qq_profile import C11, FRAMES, receipt


def emit(code, out, scope="", timed=False):
    return "".join(events.instrument(iter(code.splitlines(True)), FRAMES, out, scope, timed))


def profile(timed):
    primary = dict(receipt("instrumented-c11", "f"), flags=events.FLAGS,
                   instrumented_c_sha256="b" * 64, clang_sha256="a"*64)
    text = "1 5 2 1 16 16" + (" 8 8" if timed else "") + "\n2 2 0 0 0 16" + (" 4 5" if timed else "")
    rows = events.decode(text + "\ndone\n", FRAMES, timed)
    return dict(schema=report.SCHEMA, build=primary, warnings=[], records=rows, instrument="",
                method="c11.events" if timed else "c11.allocations", unit=events.UNIT if timed else "requested_bytes",
                run=dict(elapsed_ns=50, user_ns=40, system_ns=15, max_rss_bytes=20,
                         stdout_bytes=3, stdout_sha256="f"*64),
                map_builds=[receipt("c11", "d", "-g"), receipt("c11", "e")],
                allocations=dict(calls=7, alloc_calls=2, realloc_calls=1, requested_bytes=16))


class Events(unittest.TestCase):
    qq = build.QQ

    def test_timed_cli_rejects_sample_only_options(self):
        driver = Path(__file__).resolve().parent / "qq_profile/run.py"
        cases = ((["--events", "--report", "missing.json"], b"--events requires a program"),
                 (["--instrument", "count", "--report", "missing.json"], b"--instrument requires"),
                 (["--direct", "--events", "missing.qq"], b"--direct requires"),
                 (["--events", "--folded", "trace.folded", "missing.qq"], b"cannot export sampled stacks"))
        for flags, message in cases:
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, "-B", driver, *flags], capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (2, b""))
                self.assertIn(message, result.stderr)

    def test_verifier_counts_on_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"

            def replay(fields, valid):
                data = profile(False)
                # A mapped receipt has its own verification status.
                data["build"].update(backend_verified=False, bounds_proved=7)
                data["map_builds"][1].update(fields)
                path.write_text(json.dumps(data))
                result = subprocess.run([self.qq, "profile", "--report", path, "--json"],
                                        capture_output=True, timeout=10)
                with self.subTest(fields=fields, reader="qq"):
                    self.assertEqual(result.returncode, 0 if valid else 1, result.stderr)
                    report = json.loads(result.stdout)
                    if valid:
                        self.assertEqual(report["build"], data["build"])
                    else:
                        self.assertIs(report["ok"], False)
                with self.subTest(fields=fields, reader="python"):
                    if valid:
                        events.validate(data)
                    else:
                        with self.assertRaisesRegex(ValueError, "verified_"):
                            events.validate(data)

            replay(dict(verified_functions=0), True)
            replay(dict(backend_verified=False, verified_instructions=0, reachable_extern_count=3), True)
            replay(dict(backend_verified=True, verified_functions=1, verified_syscalls=0), True)
            for key in ("verified_functions", "verified_instructions"):
                replay({"backend_verified": True, key: 0}, False)
            for key in ("verified_functions", "verified_instructions", "verified_branches",
                        "verified_syscalls", "verified_indirect_calls"):
                replay({"backend_verified": False, key: 1}, False)

    def test_receipt_and_focused_totals(self):
        for timed in (False, True):
            data = profile(timed)
            events.validate(data)
            result = events.rank(data, 1, "walk?")
            self.assertEqual(result["matched_functions"], 1)
            self.assertEqual(result["totals"], dict(calls=5, alloc_calls=2, realloc_calls=1, requested_bytes=16))
            self.assertEqual(result["inclusive_requested_bytes"][0]["inclusive_requested_bytes"], 16)
            self.assertEqual("self_ns" in result, timed)
            self.assertEqual(any("time off CPU" in w for w in result["warnings"]), timed)
            for path, value in [(("build", "flags"), ["-O0"]), (("map_builds", 1, "source_sha256"), "d"*64),
                                (("run", "user_ns"), False), (("allocations", "realloc_calls"), True),
                                (("allocations", "calls"), 8), (("records", "qqf_1", "line"), -1),
                                (("records", "qqf_1", "requested_bytes"), 17), (("unit",), "thread_samples"),
                                (("instrument",), "qqf_1"), (("instrument",), 9), (("build","release"), False),
                                (("records", "qqf_2", "inclusive_requested_bytes"), 1000)]:
                other = copy.deepcopy(data)
                target = other
                for field in path[:-1]:
                    target = target[field]
                target[path[-1]] = value
                with self.subTest(path=path, timed=timed), self.assertRaises(ValueError):
                    events.validate(other)

    def test_live_report_keeps_global_peak(self):
        data = profile(False)
        data["method"] = events.LIVE
        data["heap"] = dict(live_bytes=3, peak_live_bytes=12, live_blocks=1, peak_live_blocks=2,
                            unmatched_releases=0, null_results=0, tracker_capacity_bytes=6144)
        rows = data["records"]
        rows["qqf_1"].update(live_bytes=3, peak_live_bytes=12)
        rows["qqf_2"].update(live_bytes=0, peak_live_bytes=0)
        events.validate(data)
        selected = events.rank(data, 1, "qqf_2")
        self.assertEqual(selected["heap"]["peak_live_bytes"], 12)
        self.assertEqual(selected["peak_live_bytes"], [])
        self.assertEqual(events.rank(data, 1, "")["live_bytes"], [rows["qqf_1"]])
        data["machine"] = "arm64"
        after = copy.deepcopy(data)
        after["heap"]["peak_live_bytes"] = after["records"]["qqf_1"]["peak_live_bytes"] = 10
        result = compare.compare(data, after, 1, "qqf_2")
        self.assertEqual(result["heap"]["peak_live_bytes"], dict(before=12, after=10, delta=-2))
        with self.assertRaisesRegex(ValueError, "different method"):
            compare.compare(data, profile(False), 1)
        for field, value in (("live_bytes", 0), ("peak_live_bytes", 15), ("tracker_capacity_bytes", 1),
                             ("unmatched_releases", -1), ("null_results", 2), ("live_blocks", True)):
            other = copy.deepcopy(data)
            other["heap"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                events.validate(other)
        data["method"] = events.METHOD
        with self.assertRaises(ValueError):
            events.validate(data)

    def test_live_requires_consistent_sites(self):
        for header, rows in (("4 4 1 2", "1 1 1 0 2 2 2 2\n2 1 1 0 2 2 2 2\n"),
                             ("0 0 0 1", "1 1 1 0 2 2 0 0\n")):
            with self.assertRaises(ValueError):
                events.decode(f"heap {header} 0 0 6144\n{rows}done\n", FRAMES, heap={})

    def test_live_request_lifetimes(self):
        sequential = "1 1 1 0 12 12 0 12\n2 1 1 0 17 17 17 17\n"
        for heap, rows in (("17 29 1 1 0 0", sequential), ("17 17 1 1 0 1", sequential),
                           ("0 0 0 1 0 1", "1 1 1 0 1 1 0 0\n2 1 1 0 3 3 0 0\n"),
                           ("2 12 1 1 0 0", "1 1 1 0 12 12 2 12\n"),
                           ("0 11 0 1 0 0", "1 1 1 0 12 12 0 11\n")):
            with self.subTest(heap=heap), self.assertRaises(ValueError):
                events.decode(f"heap {heap} 6144\n{rows}done\n", FRAMES, heap={})
        events.decode("heap 17 17 1 1 0 0 6144\n" + sequential + "done\n", FRAMES, heap={})

    def test_incomplete_or_inconsistent(self):
        row = "1 2 1 0 4 5\n"
        for bad in (row, row + "incomplete\n", "done\n", row * 2 + "done\n",
                    "3 2 0 0 0 0\ndone\n", "1 2 1 0 6 5\ndone\n", "1 -1 0 0 0 0\ndone\n",
                    "1 18446744073709551616 0 0 0 0\ndone\n", "1 1 0 0 1 1\ndone\n"):
            with self.subTest(record=bad), self.assertRaises(ValueError):
                events.decode(bad, FRAMES)
        with self.assertRaises(ValueError):
            events.decode("1 2 0 0 0 0 6 5\ndone\n", FRAMES, True)
        for code, scope in ((C11, "unmatched"), (C11 + C11, ""), (C11.replace("qqf_1", "qqf_2"), ""),
                            (C11.replace("QQ_PACKED", "QQ_CHANGED"), ""), (C11.split("static void qqf_2")[0], "")):
            with self.assertRaises(ValueError):
                emit(code, Path("events.txt"), scope)


@unittest.skipUnless(hasattr(os, "wait4") and shutil.which("clang"), "requires POSIX clang")
class Compiled(unittest.TestCase):
    qq = build.QQ

    def test_compare_relocated_source_paths(self):
        compiler = shutil.which(self.qq)
        if compiler is None:
            self.fail(f"required qq compiler {self.qq!r} is missing or not executable")
        driver = Path(__file__).resolve().parent / "qq_profile/run.py"
        driver_command = [sys.executable, "-B", driver, "--qq", Path(compiler).resolve()]
        command = [*driver_command, "--allocations"]
        program = ("import first/calc as first\nimport second/calc as second\n"
                   "main() uses io: print_u(first.count(2)+second.count(3))\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profiles = []
            for copy_name, absolute in (("before", False), ("after", True)):
                cwd = root / copy_name
                for module, dividend in (("first", 20), ("second", 24)):
                    path = cwd / "src" / module / "calc.qq"
                    path.parent.mkdir(parents=True)
                    # The checked division emits named C11 stack frames.
                    path.write_text(f"pub count(n uint) uint: {dividend}/n\n")
                # A nested link to the project belongs to the source spelling.
                (cwd / "mirror").symlink_to(cwd, target_is_directory=True)
                entry, save = Path("mirror/src/main.qq"), cwd / "profile.json"
                (cwd / entry).write_text(program)
                if absolute:
                    alias = root / "linked"
                    alias.symlink_to(cwd, target_is_directory=True)
                    entry = alias / entry
                subprocess.run([*command, "--save", save, entry], cwd=cwd,
                               check=True, capture_output=True)
                profiles.append(json.loads(save.read_bytes()))
            result = compare.compare(*profiles, 10, "count")
            self.assertEqual(result["stdout_sha256"], hashlib.sha256(b"18\n").hexdigest())
            self.assertEqual({r["file"]: (r["calls"]["before"], r["calls"]["after"]) for r in result["hotspots"]},
                             {"mirror/src/first/calc.qq": (1, 1), "mirror/src/second/calc.qq": (1, 1)})

            captures = []
            for copy_name, absolute in (("before", False), ("after", True)):
                cwd = root / copy_name
                entry = (root / "linked" if absolute else cwd) / "mirror/src/main.qq"
                save = cwd / "timed.json"
                subprocess.run([*driver_command, "--events", "--instrument", "count", "--save", save, entry],
                               cwd=cwd, check=True, capture_output=True)
                captures.append(save)
                replay = subprocess.run([*driver_command, "--report", save, "--json"],
                                        cwd=cwd, check=True, capture_output=True)
                replayed = json.loads(replay.stdout)
                self.assertEqual((replayed["method"], replayed["instrument"]), ("c11.events", "count"))
                self.assertEqual(sum("time off CPU" in w for w in replayed["warnings"]), 1)
            self.assertIn(b"self ms    incl ms",
                          subprocess.check_output([*driver_command, "--report", captures[0]]))
            timed = subprocess.run([*driver_command, "--compare", *captures, "--focus", "count", "--json"],
                                   check=True, capture_output=True)
            self.assertIn(b"delta self ns", subprocess.check_output([*driver_command, "--compare", *captures]))
            result = json.loads(timed.stdout)
            self.assertEqual([w.split()[0] for w in result["warnings"] if "time off CPU" in w], ["before", "after"])
            self.assertEqual((result["method"], result["unit"], result["stdout_sha256"]),
                             ("c11.events", events.UNIT, hashlib.sha256(b"18\n").hexdigest()))
            self.assertEqual({r["file"]: (r["calls"]["before"], r["calls"]["after"])
                              for r in result["hotspots"]},
                             {"mirror/src/first/calc.qq": (1, 1), "mirror/src/second/calc.qq": (1, 1)})
            self.assertTrue(all("self_ns" in r and "inclusive_ns" in r for r in result["hotspots"]))

    def live_capture(self, body, fail_resize=False):
        with tempfile.TemporaryDirectory() as root:
            out, exe = Path(root) / "live.txt", Path(root) / "run"
            src = C11.split("static __attribute__")[0] + body
            code = "".join(events.instrument(src.splitlines(True), FRAMES, out, live=True))
            if fail_resize:
                code = code.replace("void *result = realloc(p, n);",
                                    "void *result = p ? (errno = ENOMEM, (void *)0) : realloc(p, n);")
            subprocess.run(["clang", *events.FLAGS, "-x", "c", "-", "-o", exe],
                           input=code, text=True, check=True)
            subprocess.run([exe], check=True, timeout=15)
            heap = {}
            rows = events.decode(out.read_text(), FRAMES, heap=heap)
            return rows, heap

    def test_live_unfinished_outside_request(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.live_capture("""
static void qqf_1(void) {
}
static void qqf_2(void) {
}
static void *task(void *p) {
    qp_request(21, 0); /* Stop between recording the request and tracking its result. */
    return p;
}
int main(void) {
    pthread_t t;
    return pthread_create(&t, NULL, task, NULL) || pthread_join(t, NULL);
}
""")

    def test_live_unfinished_tracker_update(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.live_capture("""
static void qqf_1(void) {
}
static void qqf_2(void) {
}
int main(void) {
    return pthread_mutex_lock(&qp_lock);
}
""")

    def test_live_storage_and_thread_handoff(self):
        rows, heap = self.live_capture("""
static void *a, *b;
static void qqf_1(void) {
    a = malloc(37);
    b = calloc(4, 5);
}
static void *qqf_2(void *unused) {
    a = realloc(a, 69);
    free(b);
    return NULL;
}
int main(void) {
    pthread_t thread;
    qqf_1();
    if (pthread_create(&thread, NULL, qqf_2, NULL) || pthread_join(thread, NULL)) return 1;
    free(a);
    free((malloc)(13));
}
""")
        self.assertEqual((heap["live_bytes"], heap["peak_live_bytes"], heap["live_blocks"],
                          heap["peak_live_blocks"], heap["unmatched_releases"]), (0, 89, 0, 2, 1))
        self.assertEqual((rows["qqf_1"]["peak_live_bytes"], rows["qqf_2"]["peak_live_bytes"]), (57, 69))
        for bad in (dict(heap, live_bytes=3), dict(heap, peak_live_bytes=20),
                    dict(heap, live_blocks=3), dict(heap, null_results=True)):
            with self.assertRaises(ValueError):
                events.check_heap(bad, rows, events.totals(rows))

    def test_live_map_growth(self):
        n = 4096
        _, heap = self.live_capture(f"""
static void *p[{n}];
static void qqf_1(void) {{
    for (int i = 0; i < {n}; ++i) p[i] = malloc(i % 19 + 1);
}}
static void qqf_2(void) {{
    for (int i = 0; i < {n}; ++i) free(p[(i * 17) % {n}]);
}}
int main(void) {{ qqf_1(); qqf_2(); }}
""")
        self.assertEqual((heap["live_blocks"], heap["peak_live_blocks"], heap["unmatched_releases"]),
                         (0, n, 0))
        self.assertEqual(heap["peak_live_bytes"], sum(i % 19 + 1 for i in range(n)))

    def test_live_failed_resize(self):
        rows, heap = self.live_capture("""
static void *p;
static void qqf_1(void) {
    p = realloc(NULL, 31);
}
static void qqf_2(void) {
    errno = 0;
    if (realloc(p, 47) || errno != ENOMEM) abort();
    free(NULL);
}
int main(void) {
    qqf_1();
    if (!p) return 1;
    qqf_2();
    return 0;
}
""", fail_resize=True)
        self.assertEqual((heap["live_bytes"], heap["peak_live_bytes"], heap["null_results"],
                          heap["live_blocks"], heap["peak_live_blocks"]), (31, 31, 1, 1, 1))
        self.assertEqual((rows["qqf_1"]["live_bytes"], rows["qqf_2"]["live_bytes"]), (31, 0))

    def test_live_ambiguous_resize(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.live_capture("""
static void *p;
static void qqf_1(void) {
    p = malloc(8);
}
static void qqf_2(void) {
    if (realloc(p, 0)) abort();
}
int main(void) { qqf_1(); qqf_2(); }
""", fail_resize=True)

    def test_live_parallel(self):
        rows, heap = self.live_capture("""
static void qqf_1(void) {
    void *p[256];
    for (size_t i = 0; i < 256; ++i) p[i] = calloc(1, i + 1);
    for (size_t i = 0; i < 256; ++i) free(p[i]);
}
static void *qqf_2(void *args) {
    for (int i = 0; i < 16; ++i) qqf_1();
    return NULL;
}
int main(void) {
    pthread_t workers[4];
    for (int i = 0; i < 4; ++i) if (pthread_create(workers + i, NULL, qqf_2, NULL)) return 1;
    for (int i = 0; i < 4; ++i) if (pthread_join(workers[i], NULL)) return 2;
}
""")
        self.assertEqual((heap["live_blocks"], heap["unmatched_releases"], heap["null_results"]), (0, 0, 0))
        self.assertEqual((rows["qqf_1"]["calls"], rows["qqf_1"]["alloc_calls"]), (64, 16384))
        self.assertTrue(256 <= heap["peak_live_blocks"] <= 1024)
        self.assertEqual(rows["qqf_1"]["peak_live_bytes"], heap["peak_live_bytes"])

    def test_scoped_calls_allocations_and_exit(self):
        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / os.fsdecode(b'caf\xc3\xa9 ? "events".txt')
            exe = Path(root) / "run"
            for timed in (False, True):
                for scope in ("", "qqf_2"):
                    code = emit(C11, out, scope, timed)
                    subprocess.run(["clang", *events.FLAGS, "-x", "c", "-", "-o", exe],
                                   input=code, text=True, check=True)
                    subprocess.run([exe], check=True)
                    rows = events.decode(out.read_text(), FRAMES, timed)
                    out.unlink()
                    measured = rows[scope or "qqf_1"]
                    self.assertEqual((measured["alloc_calls"], measured["realloc_calls"],
                                      measured["requested_bytes"]), (1, 1, 23))
                    self.assertEqual("qqf_1" in rows, not scope)
                    self.assertEqual(rows["qqf_2"]["inclusive_requested_bytes"], 23)
                    self.assertEqual(sum(r["requested_bytes"] for r in rows.values()), 29)
                    self.assertEqual("self_ns" in measured, timed)
                    subprocess.run([exe, "exit"], check=True)
                    with self.assertRaises(ValueError):
                        events.decode(out.read_text(), FRAMES, timed)
                    out.unlink()

    def test_generated_sources_match_receipts(self):
        with tempfile.TemporaryDirectory() as root:
            dest = Path(root)
            code = C11.replace("free(calloc(2, 3));",
                               'FILE *f=fopen(__FILE__, "a"); fputs("/* changed */", f); fclose(f);')
            (dest / "plain.c").write_text(code)
            receipts = profile(False)["map_builds"]
            args = SimpleNamespace(qq=None, program=None, argv=[])
            with patch.object(build, "map_build", return_value=(receipts, FRAMES)):
                with self.assertRaisesRegex(ValueError, "mapped build"):
                    events.capture(args, dest)
                receipts[1].update(artifact_sha256=build.digest(dest / "plain.c"), artifact_bytes=len(code.encode()))
                with self.assertRaisesRegex(ValueError, "source changed during capture"):
                    events.capture(args, dest)

    def test_threads_recursion_and_clock_free_capture(self):
        code = C11.split("static void qqf_2")[0] + """
#include <pthread.h>
static void qqf_2(int n) {
    qqf_1();
    if (n) qqf_2(n-1);
}
static void *worker(void *data) {
    for(int i=0; i<201; i++) qqf_2(2);
    return data;
}
int main(void) {
    pthread_t ts[4];
    for(int i=0; i<4; i++) if(pthread_create(&ts[i], NULL, worker, NULL)) return 1;
    for(int i=0; i<4; i++) if(pthread_join(ts[i], NULL)) return 2;
    puts("ok");
}
"""
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            (dest / "plain.c").write_text(code)
            receipts = profile(False)["map_builds"]
            receipts[1].update(artifact_sha256=build.digest(dest / "plain.c"), artifact_bytes=len(code.encode()))
            args = SimpleNamespace(qq=None, program=None, argv=[])
            with patch.object(build, "map_build", return_value=(receipts, FRAMES)):
                data = events.capture(args, dest)
            events.validate(data)
            n = 4*201*3
            self.assertEqual(data["allocations"], dict(calls=n*2, alloc_calls=n, realloc_calls=n, requested_bytes=n*23))
            self.assertEqual(data["records"]["qqf_2"]["inclusive_requested_bytes"], n*46)
            self.assertEqual(data["run"]["stdout_sha256"], hashlib.sha256(b"ok\n").hexdigest())
            self.assertNotIn("self_ns", data["records"]["qqf_2"])
            if shutil.which("nm"):
                symbols = subprocess.check_output(["nm", "-u", dest / "instrumented"], text=True)
                self.assertNotIn("clock_gettime", symbols)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--qq", default=build.QQ)
    args, rest = parser.parse_known_args()
    Events.qq = Compiled.qq = args.qq
    unittest.main(argv=[sys.argv[0], *rest])
