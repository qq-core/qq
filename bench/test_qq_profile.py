"""Replay profiler fixtures without QQ, macOS sample or a running workload."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qq_profile import build, report, sampling


DEBUG = r'''#line 7 "dir/caf\303\251.qq"
static void qqf_1(void) {
#line 7 "dir/caf\303\251.qq"
qq_frame qq_here={qq_top,"walk\?","caf\303\251.qq",7};qq_top=&qq_here;
#line 8 "dir/caf\303\251.qq"
}
static void qqf_2(int stop) {
}
'''
C11 = '''#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#define QQ_PACKED __attribute__((packed))
static __attribute__((malloc)) void *allocate(void) { return malloc(7); }
static inline void qqf_1(void) {
    void *p = allocate();
    free(realloc(p, 16));
}
static void qqf_2(int stop) {
    qqf_1();
    if (stop) exit(0);
}
int main(int argc, char **argv) {
    free(calloc(2, 3));
    qqf_2(argc > 1);
}
'''
FRAMES = {"qqf_1": dict(name="walk?", file="dir/café.qq", line=7),
          "qqf_2": dict(name="qqf_2", file=None, line=0)}
GRAPH = """Call graph:
    6 Thread_1: Main
    + 4 qqf_1  (in app)
    + ! 3 qqf_1  (in app)
    + !   2 slow  (in A)
    + 1 qqf_1.cold.1  (in app)
    4 Thread_1  DispatchQueue_5: name
      4 qqf_1  (in app)
        3 slow  (in B)
    3 Thread_2: Worker
      2 qqf_1  (in C)

Total number in stack (recursive counted multiple, when >=5):
"""


def receipt(target, digest, *extra):
    return dict(schema=1, target=target, compiler="0.8.20", compiler_sha256="a" * 64,
                source_sha256="b" * 64, artifact_sha256=digest * 64, artifact_bytes=1, release=True,
                flags=["-t", target, "--release", "-O3", *extra])


class Mapping(unittest.TestCase):
    def test_inline_escaped_and_synthetic(self):
        self.assertEqual(build.symbols(iter(DEBUG.splitlines(True)), iter(C11.splitlines(True))), FRAMES)

    def test_frame_annotation_preserves_source_checks(self):
        debug = DEBUG.replace("qq_here=", "qq_here QQ_TEMP=")
        self.assertEqual(build.symbols(debug.splitlines(), C11.splitlines()), FRAMES)
        for bad in (debug.replace(',"caf', ',"other'), debug.replace(',7};', ',9};')):
            with self.subTest(debug=bad), self.assertRaisesRegex(ValueError, "frame locations disagree"):
                build.symbols(bad.splitlines(), C11.splitlines())

    def test_capture_relative_paths_keep_boundaries(self):
        original = r"dir/caf\303\251.qq"
        cases = (
            ("/work/dir/café.qq", "dir/café.qq"),
            ("/worktree/dir/café.qq", "/worktree/dir/café.qq"),
            ("/work/dir/../dir/café.qq", "/work/dir/../dir/café.qq"),
            ("/work/std/café.qq", "/work/std/café.qq"),
            ("std/café.qq", "std/café.qq"),
        )
        for source, expected in cases:
            debug = DEBUG.replace(original, source)
            mapped = build.symbols(debug.splitlines(), C11.splitlines(), cwd="/work")
            self.assertEqual(mapped["qqf_1"]["file"], expected)
        debug = DEBUG.replace(original, r"/work/dir/caf\303\251.qq")
        debug = debug.replace("static void qqf_2", f'#line 11 "{original}"\nstatic void qqf_2')
        mapped = build.symbols(debug.splitlines(), C11.splitlines(), cwd="/work")
        self.assertEqual([mapped[key]["file"] for key in mapped], ["/work/dir/café.qq", "dir/café.qq"])

    def test_debug_enum_and_local_after_opening_brace(self):
        alias = "typedef uint32_t qqet_0_Kind;"
        source = DEBUG.replace("void qqf_1(void) {", "qqet_0_Kind qqf_1(qqet_0_Kind* qqv_0) { qqs_150* qqv_1;")
        plain = C11.replace("void qqf_1(void)", "uint32_t qqf_1(uint32_t* qqv_0)")
        self.assertEqual(build.symbols([alias, *source.splitlines()], plain.splitlines()), FRAMES)
        for malformed in ([], [alias, alias], [alias.replace("32", "16")], [alias.replace("_Kind", "_Other")]):
            with self.subTest(aliases=malformed), self.assertRaises(ValueError):
                build.symbols([*malformed, *source.splitlines()], plain.splitlines())

    def test_conflicting_locations_or_signatures(self):
        for bad in (DEBUG.replace(',"caf', ',"other'), DEBUG.replace(',7};', ',9};'),
                    DEBUG.replace('int stop', 'long stop'), DEBUG + DEBUG, DEBUG.split("static void qqf_2")[0], ''):
            with self.subTest(debug=bad), self.assertRaises(ValueError):
                build.symbols(bad.splitlines(), C11.splitlines())


class Sampling(unittest.TestCase):
    def test_direct_ranges_without_header(self):
        nm = ("0000000100000440 t _Report.read\n"
              "0000000100000480 t _std/json.ObjIter.next\n")
        commands = ("segname __TEXT\n vmaddr 0x100000000\n vmsize 0x1000\n"
                    "sectname __text\n segname __TEXT\n addr 0x100000440\n size 0x80\n")
        self.assertEqual(sampling.direct_text_ranges(nm, commands), {
            0x440: (0x480, ["Report.read"]),
            0x480: (0x4c0, ["std/json.ObjIter.next"]),
        })
        header = "0000000100000000 T __mh_execute_header\n" + nm
        self.assertEqual(sampling.direct_text_ranges(header, commands), sampling.direct_text_ranges(nm, commands))
        collision = nm.replace("_Report.read", "__mh_execute_header")
        self.assertEqual(sampling.direct_text_ranges(collision, commands)[0x440],
                         (0x480, ["_mh_execute_header"]))
        for bad in ("", commands + commands, commands.replace("size 0x80", "size 0x1000")):
            with self.subTest(commands=bad), self.assertRaises(ValueError):
                sampling.direct_text_ranges(nm, bad)

    def setUp(self):
        self.data = dict(schema=report.SCHEMA, method="macos.sample", unit="thread_samples",
                         warnings=[], interval_ms=1, requested_seconds=2, build=receipt("native", "c"),
                         image_uuid="61616161-6161-6161-6161-616161616161", sample_uuid_verified=True,
                         run=dict(elapsed_ns=100, user_ns=40, system_ns=15, max_rss_bytes=20,
                                  stdout_bytes=3, stdout_sha256="f" * 64),
                         map_builds=[receipt("c11", "d", "-g"), receipt("c11", "e")],
                         **sampling.parse_sample(GRAPH, "app", FRAMES))

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folded = Path(tmp.name) / "trace.folded"
        self.cli = [sys.executable, "-B", Path(__file__).parent / "qq_profile/run.py",
                    "--qq", "missing", "--json"]

    def test_recursive_weights_and_repeated_threads(self):
        r = report.rank(self.data, 20)
        self.assertEqual((r["samples"], r["threads"]), (13, 2))
        self.assertEqual((r["source_samples"], r["source_leaf_samples"],
                          r["unresolved_samples"], r["empty_samples"]), (8, 3, 1, 2))
        self.assertEqual({f["id"]: f["self_samples"] for f in r["self"]},
                         {"qqf_1": 3, "A!slow": 2, "B!slow": 3, "C!qqf_1": 2,
                          "qqf_1.cold.1": 1, sampling.NO_STACK: 2})
        self.assertEqual(r["inclusive"][0]["inclusive_samples"], 8)

    def test_focused_summary_keeps_descendant_paths(self):
        out = self.folded
        r = report.rank(self.data, 1, "walk?", out)
        self.assertEqual((r["matched_samples"], r["samples"]), (8, 13))
        self.assertEqual(len(r["paths"]), 1)
        self.assertEqual(r["descendants"][0]["id"], "B!slow")
        for module in ("A", "B"):
            self.assertIn(f"{module}!slow", out.read_text(encoding="utf-8"))
        self.assertEqual(sorted(int(s.rsplit(" ", 1)[1]) for s in out.read_text(encoding="utf-8").splitlines()),
                         [1, 2, 2, 3])

    def test_scoped_callers_count_the_first_match_at_full_weight(self):
        recursive = ["A!slow", "qqf_1", "B!slow", "A!slow", "B!slow"]
        stacks = [[recursive, n] for n in (2, 3)] + [
            [["A!slow", "B!slow"], 3], [["B!slow", "qqf_1"], 2], [["qqf_1"], 3],
        ]
        data = dict(self.data, stacks=stacks)
        default = report.rank(data, 2, "B!slow")
        self.assertEqual(default["matched_samples"], 10)
        self.assertEqual([(f["id"], f["focus_samples"]) for f in default["callers"]],
                         [("qqf_1", 5), ("A!slow", 3)])
        self.assertEqual(default["unattributed_caller_samples"], 2)
        scoped = report.rank(data, 2, "B!slow", callers_in="A!slow")
        self.assertEqual([(f["id"], f["focus_samples"]) for f in scoped["callers"]], [("A!slow", 8)])
        self.assertEqual(scoped["unattributed_caller_samples"], 2)
        filtered = report.rank(data, 2, "B!slow", callers_in="missing")
        self.assertEqual((filtered["callers"], filtered["unattributed_caller_samples"]), ([], 10))
        self.assertEqual(len(report.rank(data, 1, "B!slow")["callers"]), 1)
        self.assertNotIn("callers", report.rank(data, 2))
        self.assertNotIn("callers", report.rank(data, 2, "B!slow", comparison=True))

    def test_focused_sample_warnings(self):
        data = dict(self.data, samples=199, stacks=[[["qqf_1", "A!slow"], 99], [["qqf_1", "B!slow"], 100]])
        empty = report.rank(data, 1, "missing")
        self.assertIn("No definite matches for --focus", " ".join(empty["warnings"]))
        sparse = report.rank(data, 1, "A!slow")
        self.assertIn("Few samples matched --focus (99 of 199)", " ".join(sparse["warnings"]))
        self.assertEqual(sparse["sample_resolution_pct"], 100 / 199)
        self.assertEqual(report.rank(data, 1, "B!slow")["warnings"], [])
        short = dict(self.data, warnings=["Few samples."])
        self.assertEqual(report.rank(short, 1, "walk?")["warnings"], short["warnings"])

    def test_deep_unmapped_stack(self):
        out = self.folded
        r = report.rank(dict(self.data, stacks=[[["A!slow"] * 400, 13]]), 1, folded=out)
        self.assertTrue(r["warnings"])
        self.assertLess(len(r["paths"][0]["stack"]), 400)
        self.assertEqual(out.read_text(encoding="utf-8").count("A!slow"), 400)

    def test_invalid_graph_or_weights(self):
        for bad in (GRAPH.split("Total")[0], GRAPH.replace("3 qqf_1", "5 qqf_1"),
                    GRAPH.replace("+ !   2", "+ !  2"), GRAPH + GRAPH,
                    GRAPH.replace("4 qqf_1  (in app)", "4 Thread_3")):
            with self.subTest(graph=bad), self.assertRaises(ValueError):
                sampling.parse_sample(bad, "app", FRAMES)
        for stack, n in (([], 13), (["unknown"], 13), (["qqf_1"], True),
                         (["qqf_1", sampling.NO_STACK], 13), (["qqf_1"], 12)):
            with self.subTest(stack=stack, n=n), self.assertRaises(ValueError):
                report.rank(dict(self.data, stacks=[[stack, n]]), 2)

    def test_sample_counts_and_locations_at_u64_limit(self):
        target = "x86_64-linux"
        limit = (1 << 64) - 1
        key = f"walk@0x{limit-2:x}"
        frame = dict(name="walk", image="app", symbol="walk", file="app.qq", line=limit, column=1,
                     image_start=limit-2, image_end=limit)
        capture = dict(self.data, method="linux.sigprof", unit="cpu_samples", machine="x86_64", threads=1,
                       build=dict(receipt(target, "a"), flags=["-t", target, "--profile"]), map_builds=[],
                       samples=limit, frames={key: frame}, stacks=[[[key], limit]], leaf_sites=[[0, limit-1, limit]],
                       pc_lines=[[limit-1, "app.qq", limit]])
        result = report.rank(capture, 1)
        self.assertEqual(result["sites"][0]["image_offset"], limit-1)
        self.assertEqual(result["sites"][0]["self_samples"], limit)
        too_large = limit + 1
        edits = [
            dict(samples=too_large, stacks=[[[key], too_large]], leaf_sites=[[0, limit-1, too_large]]),
            dict(interval_ms=too_large),
            dict(frames={key: dict(frame, image_end=too_large)}),
            dict(frames={key: dict(frame, line=too_large)}),
            dict(pc_lines=[[limit-1, "app.qq", too_large]]),
        ]
        for fields in edits:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                report.rank(dict(capture, **fields), 1)

    def native(self, extra=""):
        nm = ("0000000100000000 T __mh_execute_header\n"
              "0000000100000030 t _qqf_1\n" + extra +
              "0000000100000080 T _qqf_2\n00000001000000d0 S _data\n")
        graph = """Load Address: 0x200000000
Call graph:
    8 Thread_3: Main
    + 6 qqf_1  (in app) + 12  [0x20000003c]
    + ! 3 qqf_2  (in app) + 0,24,...  [0x200000080,0x200000098,...]
    + 1 qqf_1  (in app) + 12  [0x20000003c]
    + 1 qqf_1  (in app) + 80  [0x200000080]

Total number in stack
"""
        data = sampling.parse_sample(graph, "app", FRAMES, sampling.text_ranges(nm))
        return dict(self.data, **data)

    def test_native_offsets_grouping_and_relocation(self):
        data = self.native()
        r = report.rank(data, 10)
        self.assertEqual((r["samples"], r["located_samples"], r["grouped_samples"]), (8, 4, 3))
        self.assertEqual((r["source_samples"], r["source_leaf_samples"]), (7, 4))
        exact, = r["sites"]
        self.assertEqual((exact["image_offset"], exact["symbol_offset"], exact["self_samples"]),
                         (60, 12, 4))
        self.assertNotIn("20000003c", json.dumps(data))
        only = report.rank(data, 10, "qqf_2")
        self.assertEqual((only["matched_samples"], only["grouped_samples"], only["sites"]), (3, 3, []))
        self.assertIn("qqf_1 [unverified]", data["frames"])
        data["leaf_sites"][0][2] += 1
        with self.assertRaises(ValueError):
            report.rank(data, 10, folded=self.folded)
        self.assertFalse(self.folded.exists())

    def test_folded_native_names_count_once(self):
        data = self.native("0000000100000030 t _qqf_8\n")
        r = report.rank(data, 10)
        self.assertEqual((r["source_samples"], r["shared_samples"]), (0, 7))
        key, = data["shared_symbols"]
        self.assertEqual([x["symbol"] for x in data["shared_symbols"][key]], ["qqf_1", "qqf_8"])
        focus = report.rank(data, 1, "walk?")
        self.assertEqual((focus["matched_samples"], focus["possible_shared_samples"]), (0, 7))
        self.assertTrue(any("ambiguous" in w for w in focus["warnings"]))
        alias = data["shared_symbols"][key][0]
        alias["symbol"] = None
        with self.assertRaises(ValueError):
            report.rank(data, 1)
        alias["symbol"] = "qqf_1"
        data["frames"][key].update(FRAMES["qqf_1"])
        with self.assertRaises(ValueError):
            report.rank(data, 1)

    def test_native_bad_site_and_counts(self):
        with self.assertRaises(ValueError):
            sampling.text_ranges("nothing to measure")
        for idx, value in [(0, -1), (0, True), (1, 0), (1, 1024), (2, True), (2, 77)]:
            data = self.native()
            data["leaf_sites"][0][idx] = value
            with self.subTest(field=idx, value=value), self.assertRaises(ValueError):
                report.rank(data, 1)

    def test_replay_validates_frames_and_recomputes_summary(self):
        for key, fields in (("qqf_1", dict(line=True)), ("A!slow", dict(file="spoof.qq", line=3))):
            frames = dict(self.data["frames"])
            frames[key] = dict(frames[key], **fields)
            with self.subTest(key=key), self.assertRaises(ValueError):
                report.rank(dict(self.data, frames=frames), 2)
        data = self.native()
        r = report.rank(dict(data, sample_resolution_pct=1, descendants=[{}]), 2)
        self.assertNotIn("descendants", r)
        self.assertEqual(r["sample_resolution_pct"], 12.5)
        data["frames"]["qqf_1"]["image"] = "other"
        with self.assertRaises(ValueError):
            report.rank(data, 2)
        data["frames"]["qqf_1"]["image"] = "app"
        data["frames"]["qqf_1"]["image_end"] = 256
        with self.assertRaises(ValueError):
            report.rank(data, 2)

    def test_image_identity(self):
        head = "Process: app [123]\nLoad Address: 0x100\n"
        image = head + "Binary Images:\n 0x100 - 0x1ff +app arm64 <ABCD>"
        missing = head + "Binary images description not available"
        self.assertEqual(sampling.image_bounds(image, "app", 123, "abcd"), (256, 256))
        self.assertEqual(sampling.image_bounds(missing + "\n" + GRAPH, "app", 123, "abcd"), (256, None))
        for bad in (missing, image.replace("123", "124"), image.replace("ABCD", "ABCE"),
                    image + "\n" + image, image.replace("Address: 0x100", "Address: 0x200")):
            with self.assertRaises(ValueError):
                sampling.image_bounds(bad, "app", 123, "abcd")

    def test_saved_receipts(self):
        build.validate(self.data)
        for key, bad in (("image_uuid", "bad"), ("sample_uuid_verified", 1), ("requested_seconds", 0),
                         ("run", dict(self.data["run"], user_ns=-1))):
            with self.subTest(field=key), self.assertRaises(ValueError):
                build.validate(dict(self.data, **{key: bad}))
        for i, key, value in ((0, "source_sha256", "f" * 64), (1, "compiler_sha256", "f" * 64),
                              (0, "flags", self.data["map_builds"][1]["flags"]),
                              (1, "target", "native"), (1, "release", False), (0, "artifact_bytes", True)):
            maps = list(self.data["map_builds"])
            maps[i] = {**maps[i], key: value}
            with self.subTest(field=key), self.assertRaises(ValueError):
                build.validate(dict(self.data, map_builds=maps))

    def test_direct_macos_receipt(self):
        frames = {"walk": dict(name="walk", image="app", symbol="walk", image_start=0x40, image_end=0x80)}
        direct = dict(self.data, machine="arm64", map_builds=[],
                      build=dict(receipt("aarch64", "c"), flags=build.flags("aarch64"),
                                 backend_verified=True), frames=frames, shared_symbols={},
                      stacks=[[["walk"], 13]], leaf_sites=[[0, None, 13]])
        build.validate(direct)
        path = self.folded.with_name("direct.json")
        path.write_text(json.dumps(direct))
        summary = json.loads(subprocess.check_output([*self.cli, "--report", path]))
        self.assertEqual(summary["source_samples"], 0)
        self.assertEqual(summary["warnings"], direct["warnings"])
        for bad in (dict(direct, machine="x86_64"),
                    dict(direct, map_builds=self.data["map_builds"]),
                    dict(direct, build=dict(direct["build"], backend_verified=False)),
                    dict(direct, build={k: v for k, v in direct["build"].items() if k != "backend_verified"}),
                    dict(direct, build=dict(direct["build"], flags=build.flags("native")))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                build.validate(bad)
        for bad in (dict(direct, frames={"walk": dict(frames["walk"], file="invented.qq", line=1)}),
                    dict(direct, pc_lines=[[12, "invented.qq", 1]]),
                    dict(direct, shared_symbols={"shared": [{"symbol": "a", "file": "invented.qq"}]})):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "no source locations"):
                report.rank(bad, 2)

    def test_sample_uuid_policy(self):
        verified = self.folded.with_name("verified.json")
        missing = self.folded.with_name("missing.json")
        verified.write_text(json.dumps(self.data))
        missing.write_text(json.dumps(dict(self.data, sample_uuid_verified=False)))

        def replay(*flags):
            return json.loads(subprocess.check_output([*self.cli, *flags]))

        strict = "--require-sample-uuid"
        self.assertIs(replay("--report", missing)["sample_uuid_verified"], False)
        self.assertIs(replay(strict, "--report", verified)["sample_uuid_verified"], True)
        self.assertEqual(replay("--compare", missing, verified)["sample_uuid_verified"],
                         {"before": False, "after": True})
        for side, flags in (("report", ["--report", missing, "--folded", self.folded]),
                            ("before", ["--compare", missing, verified]),
                            ("after", ["--compare", verified, missing])):
            with self.subTest(side=side):
                result = subprocess.run([*self.cli, strict, *flags], capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertEqual(json.loads(result.stderr), {"error": "missing_sample_uuid", "input": side})
                self.assertFalse(self.folded.exists())
        other = self.folded.with_name("other.json")
        other.write_text(json.dumps(dict(self.data, image_uuid="62626262-6262-6262-6262-626262626262",
                                        build=dict(self.data["build"], artifact_sha256="7" * 64))))
        self.assertEqual(replay(strict, "--compare", verified, other)["sample_uuid_verified"],
                         {"before": True, "after": True})

    def test_replay_cli(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sample.json"
            replay = [*self.cli, "--report", path]
            path.write_text(json.dumps(self.data))
            summary = json.loads(subprocess.check_output(replay))
            self.assertEqual(summary["samples"], 13)
            self.assertIn("Locations refer to source", " ".join(summary["warnings"]))
            scoped = json.loads(subprocess.check_output([*replay, "--focus", "B!slow", "--callers-in", "dir/"]))
            self.assertEqual([(f["id"], f["focus_samples"]) for f in scoped["callers"]], [("qqf_1", 3)])
            for flags in (["--report", path], ["--compare", path, path, "--focus", "slow"]):
                invalid = subprocess.run([*self.cli, *flags, "--callers-in", "dir/"], capture_output=True)
                self.assertEqual((invalid.returncode, invalid.stdout), (2, b""))
                self.assertIn(b"--callers-in requires", invalid.stderr)
            self.data["build"]["source_sha256"] = "0" * 64
            path.write_text(json.dumps(self.data))
            result = subprocess.run(replay, capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (1, b""))

    @unittest.skipUnless(hasattr(os, "wait4"), "requires child resource accounting")
    def test_single_child_output(self):
        with tempfile.TemporaryDirectory() as root:
            code = 'import sys; open(sys.argv[1], "x").close(); print("ok")'
            cmd = [sys.executable, "-c", code, Path(root) / "once"]
            result = sampling.run_child(cmd, Path(root) / "out")
            self.assertEqual(result["stdout_bytes"], 3)
            self.assertEqual(result["stdout_sha256"], hashlib.sha256(b"ok\n").hexdigest())


if __name__ == "__main__":
    unittest.main()
